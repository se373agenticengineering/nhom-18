"""Client Claude gốc (SDK `anthropic`) cạnh client OpenAI-compatible trong `core/llm.py`.

Lý do tách client: lớp tương thích OpenAI của Anthropic không hỗ trợ prompt caching, từ chối
`temperature=0` và `response_format=json_object`. Bật bằng `LLM_PROVIDER=anthropic`, model mặc định
`claude-haiku-5-5`, key từ `LLM_API_KEY` hoặc `ANTHROPIC_API_KEY`.

Ràng buộc của model này (đã đối chiếu tài liệu migration Haiku 5.5):
- Không gửi `temperature`, `top_p`, `top_k`, không prefill assistant, không gửi `fallbacks`.
- Thinking là adaptive và bật mặc định; mức suy nghĩ chỉnh bằng `output_config.effort`.
- Phản hồi có thể bắt đầu bằng khối `thinking` (kể cả text rỗng). Khối này phải gửi lại NGUYÊN VẸN cùng
  kết quả tool, nên được giữ trong `LLMResponse.provider_blocks` -> `Message.provider_blocks`.
- `max_tokens` bắt buộc và gồm cả phần thinking.
- `usage.input_tokens` KHÔNG gồm đọc/ghi cache; `Usage.tokens_in` của dự án thì có.
"""

from __future__ import annotations

import copy
import json
import os
from typing import Any

from opsagent.core.llm import (
    DEFAULT_EFFORT,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SECONDS,
    BaseLLMClient,
    Effort,
    LLMRefusalError,
    LLMTruncatedError,
    calculate_cost,
)
from opsagent.core.schemas import LLMResponse, Message, ToolCall, Usage

DEFAULT_MODEL = "claude-haiku-5-5"

# effort của dự án -> output_config.effort. `off` không tắt được thinking của Haiku nên hạ về `low`.
_EFFORT_MAP: dict[str, str] = {"off": "low", "low": "low", "medium": "medium", "high": "high"}
# max_tokens (gồm cả thinking) theo effort
_MAX_TOKENS: dict[str, int] = {"off": 4096, "low": 4096, "medium": 8192, "high": 8192}

_CACHE_MARK: dict[str, str] = {"type": "ephemeral"}
# Trạng thái ToolResult coi là lỗi để đặt `is_error` (no_data là kết quả hợp lệ, không phải lỗi)
_ERROR_STATUSES = {"error", "denied", "invalid_param"}


def _safe_tool_name(name: str) -> str:
    """Tên tool của Anthropic không cho dấu chấm: đổi `.` -> `__` giống OpenAILLMClient."""
    return name.replace(".", "__")


def _usage_total(raw: Any) -> tuple[int, int, int, int]:
    """Trả (tokens_in gồm cả cache, tokens_out, cache_read, cache_write) từ `usage` của SDK."""
    base = int(getattr(raw, "input_tokens", 0) or 0)
    read = int(getattr(raw, "cache_read_input_tokens", 0) or 0)
    write = int(getattr(raw, "cache_creation_input_tokens", 0) or 0)
    out = int(getattr(raw, "output_tokens", 0) or 0)
    return base + read + write, out, read, write


class AnthropicLLMClient(BaseLLMClient):
    """Client Claude qua SDK chính thức, trả `LLMResponse` thống nhất với `OpenAILLMClient`."""

    provider = "anthropic"

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        client: Any | None = None,
    ):
        self.model = model or os.getenv("LLM_MODEL") or DEFAULT_MODEL
        self.api_key = api_key or os.getenv("LLM_API_KEY") or os.getenv("ANTHROPIC_API_KEY")
        self.base_url = base_url
        if client is not None:  # cho test: truyền client SDK giả
            self.client = client
            return
        if not self.api_key:
            raise ValueError(
                "Provider 'anthropic' bắt buộc phải cấu hình API key "
                "(qua tham số api_key, biến môi trường LLM_API_KEY hoặc ANTHROPIC_API_KEY)."
            )
        import anthropic

        kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "timeout": LLM_TIMEOUT_SECONDS,
            "max_retries": LLM_MAX_RETRIES,
        }
        if base_url:
            kwargs["base_url"] = base_url
        self.client = anthropic.Anthropic(**kwargs)

    # -- chuyển đổi tin nhắn ---------------------------------------------------

    @staticmethod
    def _normalize(m: Message | dict[str, Any]) -> Message:
        """Đưa tin dạng dict (kiểu OpenAI) về `Message` để xử lý một đường duy nhất."""
        if isinstance(m, Message):
            return m
        calls: list[ToolCall] = []
        for tc in m.get("tool_calls") or []:
            if isinstance(tc, ToolCall):
                calls.append(tc)
            elif isinstance(tc, dict) and isinstance(tc.get("function"), dict):
                fn = tc["function"]
                raw_args = fn.get("arguments")
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args or {})
                except (ValueError, TypeError):
                    args = {}
                calls.append(ToolCall(id=str(tc.get("id", "")), name=str(fn.get("name", "")), args=args))
            elif isinstance(tc, dict):
                calls.append(
                    ToolCall(id=str(tc.get("id", "")), name=str(tc.get("name", "")), args=tc.get("args") or {})
                )
        content = m.get("content")
        return Message(
            role=m.get("role", "user"),
            content=content if isinstance(content, str) or content is None else str(content),
            tool_calls=calls,
            tool_call_id=m.get("tool_call_id"),
            name=m.get("name"),
            provider_blocks=m.get("provider_blocks"),
        )

    @staticmethod
    def _is_error_result(content: str) -> bool:
        """Kết quả tool dạng `ToolResult` JSON có status lỗi thì đánh dấu `is_error`."""
        text = content.lstrip()
        if not text.startswith("{"):
            return False
        try:
            data = json.loads(text)
        except ValueError:
            return False
        return isinstance(data, dict) and data.get("status") in _ERROR_STATUSES

    @classmethod
    def convert_messages(cls, messages: list[Message] | list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        """Trả (system, messages) theo định dạng Anthropic.

        - Tin `system` đầu tiên thành tham số `system`; tin `system` về sau (hiếm) đổi thành tin `user`.
        - `tool_calls` thành khối `tool_use`; các tin `tool` liên tiếp gộp vào MỘT tin `user` nhiều `tool_result`.
        - Tin assistant có `provider_blocks` thì gửi lại đúng các khối đó (giữ nguyên khối thinking).
        """
        system = ""
        out: list[dict[str, Any]] = []

        def push(role: str, blocks: list[dict[str, Any]]) -> None:
            if not blocks:
                return
            if out and out[-1]["role"] == role:  # API không nhận hai tin liền cùng vai: gộp khối
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        seen_system = False
        for raw in messages:
            m = cls._normalize(raw)
            text = m.content or ""
            if m.role == "system":
                if not seen_system:
                    system, seen_system = text, True
                elif text:
                    push("user", [{"type": "text", "text": text}])
            elif m.role == "user":
                if text:
                    push("user", [{"type": "text", "text": text}])
            elif m.role == "assistant":
                if m.provider_blocks:
                    blocks = copy.deepcopy(m.provider_blocks)
                else:
                    blocks = [{"type": "text", "text": text}] if text.strip() else []
                    blocks += [
                        {"type": "tool_use", "id": tc.id, "name": _safe_tool_name(tc.name), "input": dict(tc.args)}
                        for tc in m.tool_calls
                    ]
                push("assistant", blocks)
            elif m.role == "tool":
                block: dict[str, Any] = {"type": "tool_result", "tool_use_id": m.tool_call_id or "", "content": text}
                if cls._is_error_result(text):
                    block["is_error"] = True
                push("user", [block])  # tool liên tiếp tự gộp vào cùng một tin user
        return system, out

    @staticmethod
    def convert_tools(tools: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Đổi tool schema (kiểu OpenAI, phẳng hoặc đã là Anthropic) và trả thêm bảng tên an toàn -> tên gốc."""
        out: list[dict[str, Any]] = []
        name_map: dict[str, str] = {}
        for raw in tools or []:
            if not isinstance(raw, dict):
                continue
            if raw.get("type") == "function" and isinstance(raw.get("function"), dict):
                fn = raw["function"]
            else:
                fn = raw
            if "name" not in fn:
                continue
            orig = str(fn["name"])
            safe = _safe_tool_name(orig)
            if safe != orig:
                name_map[safe] = orig
            schema = fn.get("input_schema") or fn.get("parameters") or {"type": "object", "properties": {}}
            out.append({"name": safe, "description": fn.get("description", ""), "input_schema": schema})
        return out, name_map

    # -- gọi model -------------------------------------------------------------

    def generate(
        self,
        messages: list[Message] | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,  # nhận cho đúng interface nhưng KHÔNG gửi (Haiku 5.5 từ chối tham số lấy mẫu)
        response_format: dict[str, Any] | None = None,  # bỏ qua: prompt đã yêu cầu JSON, code kiểm bằng Pydantic
        channel: str | None = None,
        effort: Effort = DEFAULT_EFFORT,
    ) -> LLMResponse:
        system, converted = self.convert_messages(messages)
        converted_tools, name_map = self.convert_tools(tools)

        request: dict[str, Any] = {
            "model": self.model,
            "messages": converted,
            "output_config": {"effort": _EFFORT_MAP.get(effort, _EFFORT_MAP[DEFAULT_EFFORT])},
            # Cache tự động ở cấp request: dấu cache dời theo khối cuối khi hội thoại dài ra.
            "cache_control": dict(_CACHE_MARK),
        }
        if system.strip():
            # Một dấu cache ở cuối system (sau tools trong thứ tự render) để phần chung được cache riêng.
            request["system"] = [{"type": "text", "text": system, "cache_control": dict(_CACHE_MARK)}]
        if converted_tools:
            request["tools"] = converted_tools

        max_tokens = _MAX_TOKENS.get(effort, _MAX_TOKENS[DEFAULT_EFFORT])
        total = Usage()
        for attempt in (1, 2):
            res = self.client.messages.create(max_tokens=max_tokens, **request)
            tokens_in, tokens_out, read, write = _usage_total(getattr(res, "usage", None))
            total.add(
                Usage(
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    cached_tokens=read,
                    cache_write_tokens=write,
                    cost_usd=calculate_cost(
                        model=self.model,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                        cached_tokens=read,
                        provider=self.provider,
                        cache_write_tokens=write,
                    ),
                )
            )
            stop = getattr(res, "stop_reason", None)
            if stop == "refusal":
                raise LLMRefusalError("Model từ chối xử lý yêu cầu này (stop_reason=refusal).", usage=total)
            if stop == "max_tokens":
                if attempt == 1:
                    max_tokens *= 2  # thinking + câu trả lời hết chỗ: thử lại một lần với gấp đôi
                    continue
                raise LLMTruncatedError(
                    f"Câu trả lời bị cắt vì hết max_tokens ({max_tokens}) sau khi đã thử lại.", usage=total
                )
            break

        return self._to_response(res, name_map, total)

    def _to_response(self, res: Any, name_map: dict[str, str], usage: Usage) -> LLMResponse:
        texts: list[str] = []
        tool_calls: list[ToolCall] = []
        blocks: list[dict[str, Any]] = []
        has_thinking = False
        # Đọc theo `type` của từng khối, không theo vị trí: khối đầu có thể là `thinking`.
        for block in getattr(res, "content", None) or []:
            btype = getattr(block, "type", None)
            if btype == "text":
                texts.append(getattr(block, "text", "") or "")
            elif btype == "tool_use":
                raw_name = str(getattr(block, "name", ""))
                args = getattr(block, "input", None)
                tool_calls.append(
                    ToolCall(
                        id=str(getattr(block, "id", "")),
                        name=name_map.get(raw_name, raw_name),
                        args=args if isinstance(args, dict) else {"_value": args},
                    )
                )
            elif btype in ("thinking", "redacted_thinking"):
                has_thinking = True
            if hasattr(block, "model_dump"):
                blocks.append(block.model_dump(exclude_none=True))
        return LLMResponse(
            content="".join(texts),
            tool_calls=tool_calls,
            usage=usage,
            model=self.model,
            provider=self.provider,
            # Chỉ giữ khi có thinking: không có thì dựng lại từ content/tool_calls là đủ và gọn hơn.
            provider_blocks=blocks if has_thinking else None,
        )
