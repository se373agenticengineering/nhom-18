"""LLM Client Wrapper cho Business Ops Agent.

Tuân thủ yêu cầu:
- Hỗ trợ đổi provider qua .env (openai, anthropic, google, local).
- Lấy token từ `usage` thật của provider (tuyệt đối không dùng .split()).
- Tính chi phí (USD) và log `cached_tokens` phục vụ prompt caching.
- Hỗ trợ FakeLLMClient phục vụ unit test và eval lặp lại (reproducible).
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass



# Bảng giá mẫu (USD trên 1M tokens: input, output, cached input)
PRICING_PER_MILLION: dict[str, tuple[float, float, float]] = {
    "claude-3-5-sonnet-20241022": (3.00, 15.00, 0.30),
    "claude-3-5-haiku-20241022": (0.80, 4.00, 0.08),
    "gemini-3.8-flash": (0.075, 0.30, 0.01875),
    "gemini-3.8": (0.15, 0.60, 0.0375),
    "local": (0.0, 0.0, 0.0),
}


def calculate_cost(
    model: str,
    tokens_in: int,
    tokens_out: int,
    cached_tokens: int = 0,
) -> float:
    """Tính toán chi phí dựa trên số token thực tế của provider."""
    # Tìm giá tương ứng hoặc lấy giá mặc định gemini-3.8-flash
    pricing = None
    for k, v in PRICING_PER_MILLION.items():
        if k in model.lower():
            pricing = v
            break

    if not pricing:
        pricing = PRICING_PER_MILLION["gemini-3.8-flash"]

    rate_in, rate_out, rate_cached = pricing

    # Số token input chưa được cache
    non_cached_in = max(0, tokens_in - cached_tokens)
    cost = (
        (non_cached_in / 1_000_000) * rate_in
        + (cached_tokens / 1_000_000) * rate_cached
        + (tokens_out / 1_000_000) * rate_out
    )
    return round(cost, 6)


class LLMUsage(BaseModel):
    """Thông tin sử dụng tài nguyên của một lời gọi LLM."""

    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0.0)


class LLMResponse(BaseModel):
    """Kết quả trả về thống nhất từ mọi nhà cung cấp LLM."""

    content: str
    usage: LLMUsage
    model: str
    provider: str


def build_cached_prompt(
    static_system_prompt: str,
    dynamic_user_message: str,
    static_examples: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """Dựng messages theo thứ tự tĩnh trước, động sau để tận dụng Prompt Caching.

    Phần tĩnh (system prompt, định dạng, ví dụ chuẩn) đứng trước để nhà cung cấp
    (Anthropic/OpenAI/Gemini) lưu vào cache.
    Phần động (tin nhắn người dùng, dữ liệu theo thời gian thực) đặt cuối cùng.
    """
    messages: list[dict[str, str]] = [
        {"role": "system", "content": static_system_prompt.strip()}
    ]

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
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        """Thực thi gọi LLM và trả về LLMResponse thống nhất."""
        pass


class FakeLLMClient(BaseLLMClient):
    """Mock LLM Client dùng trong Unit Test và Evals offline."""

    def __init__(
        self,
        responses: list[str | Exception] | None = None,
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
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "response_format": response_format,
            }
        )

        if self.responses:
            next_resp = self.responses.pop(0)
            if isinstance(next_resp, Exception):
                raise next_resp
            content = next_resp
        else:
            content = self.default_response

        # Giả lập usage dựa trên độ dài
        tokens_in = sum(len(m.get("content", "")) for m in messages) // 4
        tokens_out = len(content) // 4
        usage = LLMUsage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=0,
            cost_usd=calculate_cost(self.model, tokens_in, tokens_out),
        )

        return LLMResponse(
            content=content,
            usage=usage,
            model=self.model,
            provider=self.provider,
        )


class OpenAILLMClient(BaseLLMClient):
    """Client cho OpenAI và các provider tương thích OpenAI (Local, vLLM, Ollama)."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        provider: str = "openai",
    ):
        import openai

        self.provider = provider
        self.model = model or os.getenv("LLM_MODEL") or "gemini-3.8-flash"
        self.api_key = api_key or os.getenv("LLM_API_KEY") or "dummy-key"
        self.base_url = base_url

        self.client = openai.OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
        )

    def generate(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if response_format:
            kwargs["response_format"] = response_format

        res = self.client.chat.completions.create(**kwargs)
        choice = res.choices[0]
        content = choice.message.content or ""

        # Lấy token từ usage thật của API
        raw_usage = res.usage
        tokens_in = raw_usage.prompt_tokens if raw_usage else 0
        tokens_out = raw_usage.completion_tokens if raw_usage else 0

        cached_tokens = 0
        if raw_usage and hasattr(raw_usage, "prompt_tokens_details") and raw_usage.prompt_tokens_details:
            cached_tokens = getattr(raw_usage.prompt_tokens_details, "cached_tokens", 0) or 0

        cost = calculate_cost(self.model, tokens_in, tokens_out, cached_tokens)

        usage = LLMUsage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cached_tokens=cached_tokens,
            cost_usd=cost,
        )

        return LLMResponse(
            content=content,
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

    if p == "openai":
        return OpenAILLMClient(model=m, api_key=k, provider="openai")
    elif p == "local":
        local_url = base_url or os.getenv("LOCAL_LLM_URL") or "http://localhost:11434/v1"
        return OpenAILLMClient(
            model=m or "qwen2.5:7b",
            api_key=k or "ollama",
            base_url=local_url,
            provider="local",
        )
    elif p in ("fake", "mock"):
        return FakeLLMClient(model=m or "fake-model")
    else:
        # Dự phòng các provider khác qua OpenAI-compatible interface
        return OpenAILLMClient(model=m, api_key=k, base_url=base_url, provider=p)
