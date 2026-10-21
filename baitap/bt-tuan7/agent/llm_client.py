"""Client LLM đa provider qua chuẩn OpenAI-compatible Chat Completions.

Hai chế độ tool:
- native: gửi `tools` cho API, đọc `tool_calls` trong response.
- prompt: mô tả tool trong system prompt, model trả khối ```tool {...}```, client tự parse.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Protocol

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


class OpenAICompatClient:
    def __init__(self, config: AgentConfig):
        from openai import OpenAI

        self.config = config
        self._client = OpenAI(base_url=config.base_url, api_key=config.api_key or "none")

    def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        if self.config.tool_mode == "prompt":
            return self._chat_prompt_mode(messages, tools)
        kwargs: dict[str, Any] = {}
        if tools:
            kwargs["tools"] = tools
        resp = self._client.chat.completions.create(
            model=self.config.model,
            messages=messages,
            temperature=self.config.temperature,
            **kwargs,
        )
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_raw": tc.function.arguments}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return LLMResponse(msg.content or "", calls, self._usage(resp, messages), resp)

    def _chat_prompt_mode(self, messages: list[Message], tools: list[dict[str, Any]]) -> LLMResponse:
        msgs = list(messages)
        if tools:
            schemas = json.dumps([t["function"] for t in tools], ensure_ascii=False, indent=1)
            msgs.insert(1 if msgs and msgs[0]["role"] == "system" else 0,
                        {"role": "system", "content": PROMPT_TOOL_INSTRUCTIONS.format(schemas=schemas)})
        resp = self._client.chat.completions.create(
            model=self.config.model, messages=msgs, temperature=self.config.temperature
        )
        content = resp.choices[0].message.content or ""
        return LLMResponse(content, parse_prompt_tool_calls(content), self._usage(resp, msgs), resp)

    @staticmethod
    def _usage(resp: Any, messages: list[Message]) -> Usage:
        u = getattr(resp, "usage", None)
        if not u:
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
