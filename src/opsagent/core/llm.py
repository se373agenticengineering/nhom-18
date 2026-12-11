"""LLM Client Wrapper cho Business Ops Agent.

Tuân thủ contracts.md & yêu cầu Issue #14:
- Hỗ trợ đổi provider qua .env (openai, gemini, local, fake).
- Hỗ trợ Tool Calling: nhận tools, parse arguments sang dict an toàn (JSON hỏng không crash).
- Lấy token từ `usage` thật của provider và log `cached_tokens`.
- Tính chi phí (USD) linh hoạt từ cấu hình môi trường, provider local/fake luôn = 0.
- Cố định temperature = 0 khi chạy ở chế độ eval.
- Báo lỗi rõ ngay khi khởi tạo nếu thiếu API key đối với provider bắt buộc (openai, gemini).
"""

from __future__ import annotations

import json
import os
import warnings
from abc import ABC, abstractmethod
from typing import Any

from opsagent.core.schemas import (
    AssistantTurn,
    LLMResponse,
    Message,
    ToolCall,
    Usage,
)

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# Bảng giá dự phòng (USD trên 1M tokens: input, output, cached input)
DEFAULT_PRICING: dict[str, tuple[float, float, float]] = {
    "gemini-3.8-flash": (0.075, 0.30, 0.01875),
    "gemini-3.8": (0.15, 0.60, 0.0375),
    "gemini-2.5-flash": (0.075, 0.30, 0.01875),
    "claude-3-5-sonnet-20241022": (3.00, 15.00, 0.30),
    "claude-3-5-haiku-20241022": (0.80, 4.00, 0.08),
    "openai/gpt-oss-120b": (0.15, 0.60, 0.075),
    "openai/gpt-oss-20b": (0.075, 0.30, 0.0375),
    "qwen/qwen3.8-27b": (0.29, 0.59, 0.145),
    # DashScope Singapore (trang model qwen3.8-flash, đọc ngày 11/12/2026). Cache đọc (implicit/explicit hit) 0,016.
    # Chưa tính giá tạo explicit cache (0,20/1M, lưu 5 phút) vì log không phân biệt được.
    "qwen3.8-flash": (0.15, 0.47, 0.016),
    "decision-model": (0.042, 0.0, 0.042),
}


def calculate_cost(
    model: str,
    tokens_in: int,
    tokens_out: int,
    cached_tokens: int = 0,
    provider: str = "",
) -> float:
    """Tính toán chi phí dựa trên cấu hình môi trường hoặc bảng giá mặc định."""
    if provider.lower() in ("local", "fake", "mock"):
        return 0.0

    env_in = os.getenv("LLM_PRICE_IN")
    env_out = os.getenv("LLM_PRICE_OUT")
    env_cached = os.getenv("LLM_PRICE_CACHED")

    if env_in is not None and env_out is not None:
        try:
            rate_in = float(env_in)
            rate_out = float(env_out)
            rate_cached = float(env_cached) if env_cached is not None else (rate_in * 0.25)
        except ValueError as e:
            warnings.warn(
                f"Lỗi parse cấu hình đơn giá LLM_PRICE_*: {e}. Gán cost_usd = 0.0",
                stacklevel=2,
            )
            rate_in, rate_out, rate_cached = (0.0, 0.0, 0.0)
    else:
        # Tra cứu bảng giá mặc định khớp chính xác theo tên model (không khớp chuỗi con)
        pricing = DEFAULT_PRICING.get(model.lower())

        if pricing:
            rate_in, rate_out, rate_cached = pricing
        else:
            warnings.warn(
                f"Chưa cấu hình đơn giá LLM_PRICE_IN/OUT cho provider '{provider}' "
                f"và model '{model}', tính cost_usd = 0.0",
                stacklevel=2,
            )
            return 0.0

    non_cached_in = max(0, tokens_in - cached_tokens)
    cost = (
        (non_cached_in / 1_000_000) * rate_in
        + (cached_tokens / 1_000_000) * rate_cached
        + (tokens_out / 1_000_000) * rate_out
    )
    return round(cost, 6)


def build_cached_prompt(
    static_system_prompt: str,
    dynamic_user_message: str,
    static_examples: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """Dựng messages theo thứ tự tĩnh trước, động sau để tận dụng Prompt Caching."""
    messages: list[dict[str, str]] = [{"role": "system", "content": static_system_prompt.strip()}]

    if static_examples:
        for ex in static_examples:
            messages.append({"role": ex["role"], "content": ex["content"]})

    messages.append({"role": "user", "content": dynamic_user_message.strip()})
    return messages


class BaseLLMClient(ABC):
    """Interface cơ sở cho các LLM Client."""

    @abstractmethod
    def generate(
        self,
        messages: list[Message] | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
        channel: str | None = None,
    ) -> LLMResponse:
        """Thực thi gọi LLM và trả về LLMResponse thống nhất."""


class FakeLLMClient(BaseLLMClient):
    """Mock LLM Client dùng trong Unit Test và Evals offline."""

    def __init__(
        self,
        responses: list[Any] | None = None,
        default_response: str = "{}",
        model: str = "fake-model",
    ):
        self.responses = list(responses) if responses else []
        self.default_response = default_response
        self.model = model
        self.provider = "fake"
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        messages: list[Message] | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
        channel: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "temperature": temperature,
                "response_format": response_format,
                "channel": channel,
            }
        )

        content: str | None = ""
        tool_calls: list[ToolCall] = []

        if self.responses:
            next_resp = self.responses.pop(0)
            if isinstance(next_resp, Exception):
                raise next_resp
            elif isinstance(next_resp, dict):
                content = next_resp.get("content", "")
                raw_tc = next_resp.get("tool_calls", [])
                tool_calls = [tc if isinstance(tc, ToolCall) else ToolCall(**tc) for tc in raw_tc]
            elif isinstance(next_resp, AssistantTurn):
                content = next_resp.content
                tool_calls = list(next_resp.tool_calls)
            else:
                content = str(next_resp)
        else:
            content = self.default_response

        # Giả lập usage
        tokens_in = 100
        tokens_out = 50
        usage = Usage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=0,
            cost_usd=0.0,
        )

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            model=self.model,
            provider=self.provider,
        )


class OpenAILLMClient(BaseLLMClient):
    """Client cho OpenAI và các provider tương thích OpenAI (Google Gemini, Local, vLLM, Ollama)."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        provider: str = "openai",
    ):
        import openai

        self.provider = provider
        env_key = os.getenv("LLM_API_KEY")
        self.api_key = api_key or env_key

        # Báo lỗi rõ nếu provider bắt buộc API key mà không có
        if self.provider in ("openai", "gemini", "groq", "dashscope") and not self.api_key:
            raise ValueError(
                f"Provider '{self.provider}' bắt buộc phải cấu hình API key "
                "(qua tham số api_key hoặc biến môi trường LLM_API_KEY)."
            )

        # Cấu hình model mặc định
        if model:
            self.model = model
        else:
            default_model = {
                "gemini": "gemini-3.8-flash",
                "groq": "openai/gpt-oss-120b",
            }.get(self.provider, "gpt-4o-mini")
            self.model = os.getenv("LLM_MODEL") or default_model

        # Cấu hình base_url
        env_base_url = os.getenv("LLM_BASE_URL")
        if base_url:
            self.base_url = base_url
        elif env_base_url:
            self.base_url = env_base_url
        elif self.provider == "gemini":
            self.base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
        elif self.provider == "groq":
            self.base_url = "https://api.groq.com/openai/v1"
        elif self.provider == "local":
            self.base_url = os.getenv("LOCAL_LLM_URL") or "http://localhost:11434/v1"
        else:
            self.base_url = None

        self.client = openai.OpenAI(
            api_key=self.api_key or "local-key",
            base_url=self.base_url,
            max_retries=5,
        )

    def generate(
        self,
        messages: list[Message] | list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
        channel: str | None = None,
    ) -> LLMResponse:
        # Cố định temperature = 0 khi chạy ở chế độ eval
        is_eval = channel == "eval" or os.getenv("OPSAGENT_CHANNEL") == "eval" or os.getenv("OPSAGENT_MODE") == "eval"
        effective_temp = 0.0 if is_eval else temperature

        # Chuẩn hoá danh sách messages cho OpenAI API
        formatted_messages: list[dict[str, Any]] = []
        for m in messages:
            if isinstance(m, Message):
                msg_dict: dict[str, Any] = {"role": m.role}
                if m.content is not None:
                    msg_dict["content"] = m.content
                if m.tool_calls:
                    msg_dict["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.args, ensure_ascii=False),
                            },
                        }
                        for tc in m.tool_calls
                    ]
                if m.tool_call_id:
                    msg_dict["tool_call_id"] = m.tool_call_id
                if m.name:
                    msg_dict["name"] = m.name
                formatted_messages.append(msg_dict)
            elif isinstance(m, dict):
                d = {k: v for k, v in m.items() if v is not None}
                # Loại bỏ tool_calls rỗng để tránh lỗi payload OpenAI
                if "tool_calls" in d and not d["tool_calls"]:
                    del d["tool_calls"]
                formatted_messages.append(d)
            else:
                formatted_messages.append(m)

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": formatted_messages,
            "temperature": effective_temp,
        }
        reasoning_effort = os.getenv("LLM_REASONING_EFFORT", "").strip()
        if reasoning_effort:
            kwargs["reasoning_effort"] = reasoning_effort
        if response_format:
            kwargs["response_format"] = response_format
        if self.provider == "dashscope" and os.getenv("LLM_ENABLE_THINKING", "0") != "1":
            # qwen3.x trên DashScope mặc định bật thinking (tốn token); tắt cho luồng xử lý thường
            kwargs["extra_body"] = {"enable_thinking": False}
        tool_name_map: dict[str, str] = {}
        if tools:
            normalized_tools: list[dict[str, Any]] = []
            for raw_tool in tools:
                if (
                    isinstance(raw_tool, dict)
                    and raw_tool.get("type") == "function"
                    and isinstance(raw_tool.get("function"), dict)
                ):
                    fn_def = dict(raw_tool["function"])
                elif isinstance(raw_tool, dict) and "name" in raw_tool:
                    fn_def = {
                        "name": raw_tool["name"],
                        "description": raw_tool.get("description", ""),
                        "parameters": raw_tool.get("parameters", {"type": "object", "properties": {}}),
                    }
                else:
                    normalized_tools.append(raw_tool)
                    continue
                orig_name = str(fn_def.get("name", ""))
                safe_name = orig_name.replace(".", "__")
                if safe_name != orig_name:
                    tool_name_map[safe_name] = orig_name
                    fn_def["name"] = safe_name
                normalized_tools.append({"type": "function", "function": fn_def})
            if normalized_tools:
                kwargs["tools"] = normalized_tools

        res = self.client.chat.completions.create(**kwargs)
        choice = res.choices[0]
        content = choice.message.content or ""

        # Parse tool_calls an toàn
        tool_calls: list[ToolCall] = []
        if getattr(choice.message, "tool_calls", None):
            for raw_tc in choice.message.tool_calls:
                tc_id = getattr(raw_tc, "id", "") or ""
                fn = getattr(raw_tc, "function", None)
                raw_fn_name = getattr(fn, "name", "") if fn else ""
                fn_name = tool_name_map.get(raw_fn_name, raw_fn_name)
                fn_args_str = getattr(fn, "arguments", "") if fn else "{}"

                try:
                    parsed_args = json.loads(fn_args_str)
                    if not isinstance(parsed_args, dict):
                        parsed_args = {"_value": parsed_args}
                except Exception as e:  # noqa: BLE001
                    # JSON hỏng: không làm sập app, giữ chuỗi gốc kèm cờ _parse_error
                    parsed_args = {
                        "raw": fn_args_str,
                        "_parse_error": True,
                        "error": str(e),
                    }

                tool_calls.append(
                    ToolCall(
                        id=tc_id,
                        name=fn_name,
                        args=parsed_args,
                    )
                )

        # Lấy token từ usage thật của API
        raw_usage = res.usage
        tokens_in = raw_usage.prompt_tokens if raw_usage else 0
        tokens_out = raw_usage.completion_tokens if raw_usage else 0

        cached_tokens = 0
        if raw_usage and hasattr(raw_usage, "prompt_tokens_details") and raw_usage.prompt_tokens_details:
            cached_tokens = getattr(raw_usage.prompt_tokens_details, "cached_tokens", 0) or 0

        cost = calculate_cost(
            model=self.model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=cached_tokens,
            provider=self.provider,
        )

        usage = Usage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=cached_tokens,
            cost_usd=cost,
        )

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            model=self.model,
            provider=self.provider,
        )


def get_llm(
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> BaseLLMClient:
    """Factory khởi tạo LLM Client theo cấu hình .env hoặc tham số truyền vào."""
    p = (provider or os.getenv("LLM_PROVIDER") or "openai").lower().strip()
    m = model or os.getenv("LLM_MODEL")
    k = api_key or os.getenv("LLM_API_KEY")
    b = base_url or os.getenv("LLM_BASE_URL")

    if p in ("fake", "mock"):
        if b:
            warnings.warn("Provider 'fake' không sử dụng base_url.", stacklevel=2)
        return FakeLLMClient(model=m or "fake-model")
    elif p == "gemini":
        return OpenAILLMClient(
            model=m,
            api_key=k,
            base_url=b or "https://generativelanguage.googleapis.com/v1beta/openai/",
            provider="gemini",
        )
    elif p == "groq":
        return OpenAILLMClient(
            model=m or "openai/gpt-oss-120b",
            api_key=k,
            base_url=b or "https://api.groq.com/openai/v1",
            provider="groq",
        )
    elif p == "dashscope":
        return OpenAILLMClient(
            model=m or "qwen3.8-flash",
            api_key=k,
            base_url=b or "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            provider="dashscope",
        )
    elif p == "local":
        return OpenAILLMClient(
            model=m or "qwen2.5:7b",
            api_key=k or "ollama",
            base_url=b or os.getenv("LOCAL_LLM_URL") or "http://localhost:11434/v1",
            provider="local",
        )
    elif p == "openai":
        return OpenAILLMClient(
            model=m,
            api_key=k,
            base_url=b,
            provider="openai",
        )
    else:
        # Dự phòng các provider khác tương thích OpenAI
        return OpenAILLMClient(
            model=m,
            api_key=k,
            base_url=b,
            provider=p,
        )
