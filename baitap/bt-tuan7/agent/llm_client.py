"""Client LLM đa provider qua chuẩn OpenAI-compatible Chat Completions.

Hai chế độ tool:
- native: gửi `tools` cho API, đọc `tool_calls` trong response.
- prompt: mô tả tool trong system prompt, model trả khối ```tool {...}```, client tự parse.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Iterator, Protocol

from .config import AgentConfig
from .types import LLMResponse, Message, ToolCall, Usage


class LLMClient(Protocol):
    def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse: ...


def estimate_tokens(messages: list[Message]) -> int:
    """Ước lượng thô ~4 ký tự / token, dùng khi provider không trả usage."""
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages) // 4


PROMPT_TOOL_INSTRUCTIONS = """Bạn có các tool sau (JSON schema):
{schemas}

Để gọi tool, trả lời DUY NHẤT một khối:
```tool
{{"name": "<tên tool>", "arguments": {{...}}}}
```
Kết quả tool sẽ được gửi lại trong tin nhắn kế tiếp. Khi đã có câu trả lời cuối, trả lời bình thường, không kèm khối tool."""

_TOOL_BLOCK = re.compile(r"```tool\s*(\{.*?\})\s*```", re.DOTALL)


def parse_arguments(raw: str | None) -> dict[str, Any]:
    """Arguments từ API là chuỗi JSON; một số provider trả rỗng, null hoặc JSON hỏng."""
    if not raw:
        return {}
    try:
        args = json.loads(raw)
    except json.JSONDecodeError:
        return {"_raw": raw}
    return args if isinstance(args, dict) else {"_raw": raw}


class OpenAICompatClient:
    def __init__(self, config: AgentConfig):
        from openai import OpenAI

        self.config = config
        self._client = OpenAI(base_url=config.base_url, api_key=config.api_key or "none",
                              timeout=config.timeout_s, max_retries=config.max_retries)

    def _request(self, messages: list[Message], tools: list[dict[str, Any]]) -> tuple[list[Message], dict[str, Any]]:
        msgs, kwargs = list(messages), {}
        if self.config.tool_mode == "prompt":
            if tools:
                schemas = json.dumps([t["function"] for t in tools], ensure_ascii=False, indent=1)
                msgs.insert(1 if msgs and msgs[0]["role"] == "system" else 0,
                            {"role": "system", "content": PROMPT_TOOL_INSTRUCTIONS.format(schemas=schemas)})
        elif tools:
            kwargs["tools"] = tools
        return msgs, kwargs

    def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        msgs, kwargs = self._request(messages, tools)
        resp = self._client.chat.completions.create(
            model=self.config.model, messages=msgs, temperature=self.config.temperature, **kwargs)
        if not getattr(resp, "choices", None):
            raise RuntimeError(f"Provider trả response không có choices: {resp!r:.300}")
        msg = resp.choices[0].message
        content = msg.content or ""
        if self.config.tool_mode == "prompt":
            calls = parse_prompt_tool_calls(content)
        else:
            calls = [ToolCall(tc.id or f"call_{uuid.uuid4().hex[:8]}", tc.function.name,
                              parse_arguments(tc.function.arguments)) for tc in msg.tool_calls or []]
        return LLMResponse(content, calls, self._usage(getattr(resp, "usage", None), msgs), resp)

    def chat_stream(self, messages: list[Message], tools: list[dict[str, Any]]) -> Iterator[str | LLMResponse]:
        """Yield từng đoạn text (str), cuối cùng yield LLMResponse đầy đủ (tool call đã gom xong)."""
        msgs, kwargs = self._request(messages, tools)
        stream = self._client.chat.completions.create(
            model=self.config.model, messages=msgs, temperature=self.config.temperature,
            stream=True, stream_options={"include_usage": True}, **kwargs)
        parts: list[str] = []
        acc: dict[int, dict[str, str]] = {}  # index -> {id, name, arguments}
        usage = None
        for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                parts.append(delta.content)
                yield delta.content
            for tc in delta.tool_calls or []:
                slot = acc.setdefault(tc.index or 0, {"id": "", "name": "", "arguments": ""})
                slot["id"] = tc.id or slot["id"]
                if tc.function:
                    slot["name"] += tc.function.name or ""
                    slot["arguments"] += tc.function.arguments or ""
        content = "".join(parts)
        if self.config.tool_mode == "prompt":
            calls = parse_prompt_tool_calls(content)
        else:
            calls = [ToolCall(s["id"] or f"call_{uuid.uuid4().hex[:8]}", s["name"], parse_arguments(s["arguments"]))
                     for _, s in sorted(acc.items())]
        yield LLMResponse(content, calls, self._usage(usage, msgs))

    @staticmethod
    def _usage(u: Any, messages: list[Message]) -> Usage:
        if not u or not getattr(u, "prompt_tokens", None):
            return Usage(prompt_tokens=estimate_tokens(messages), estimated=True)
        details = getattr(u, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) if details else 0
        return Usage(u.prompt_tokens or 0, u.completion_tokens or 0, cached or 0)


def parse_prompt_tool_calls(content: str) -> list[ToolCall]:
    calls = []
    for m in _TOOL_BLOCK.finditer(content):
        try:
            obj = json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "name" in obj:
            calls.append(ToolCall(f"call_{uuid.uuid4().hex[:8]}", obj["name"], obj.get("arguments") or {}))
    return calls
