"""Module xử lý Structured Output và vòng lặp tự sửa lỗi (Self-correction Loop).

Tuân thủ yêu cầu Issue #14:
- Ép kiểu JSON sang Schema Pydantic chỉ định.
- Vòng tự sửa tối đa 2 lần (max_retries=2), đưa lỗi của validator vào prompt.
- Cộng dồn tokens, chi phí qua các lần thử để ghi nhận vào trace.
- Khi vượt quá số lần thử, trả về lỗi có cấu trúc (ErrorInfo), không làm sập app.
"""

from __future__ import annotations

import json
import re
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field, ValidationError

from opsagent.core.llm import BaseLLMClient, LLMUsage, calculate_cost
from opsagent.core.schemas import ErrorInfo

T = TypeVar("T", bound=BaseModel)


def extract_json_str(text: str) -> str:
    """Bóc tách chuỗi JSON thuần tuý, loại bỏ markdown codeblock (```json ... ```) nếu có."""
    text = text.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if match:
        return match.group(1).strip()
    return text


class StructuredResult(BaseModel, Generic[T]):
    """Kết quả trả về từ quá trình sinh structured output có tự sửa lỗi."""

    data: Any | None = None
    raw_content: str = ""
    retries: int = Field(default=0, ge=0)
    is_valid: bool = False
    error: ErrorInfo | None = None
    total_usage: LLMUsage = Field(default_factory=LLMUsage)


def generate_structured(
    llm: BaseLLMClient,
    messages: list[dict[str, str]],
    response_model: type[T],
    max_retries: int = 2,
    temperature: float = 0.0,
) -> StructuredResult[T]:
    """Sinh dữ liệu có cấu trúc từ LLM kèm vòng lặp tự sửa lỗi tối đa `max_retries` lần."""
    current_messages = [dict(m) for m in messages]

    total_tokens_in = 0
    total_tokens_out = 0
    total_cached = 0
    total_cost = 0.0

    last_raw_content = ""
    last_error_message = ""

    for attempt in range(max_retries + 1):
        # 1. Gọi LLM
        res = llm.generate(
            messages=current_messages,
            temperature=temperature,
            response_format={"type": "json_object"},
        )

        last_raw_content = res.content
        total_tokens_in += res.usage.tokens_in
        total_tokens_out += res.usage.tokens_out
        total_cached += res.usage.cached_tokens
        total_cost += res.usage.cost_usd

        # 2. Kiểm tra định dạng JSON và Validate qua Pydantic
        clean_text = extract_json_str(res.content)
        try:
            # Thử parse JSON
            parsed_json = json.loads(clean_text)
            # Thử validate qua model
            validated_obj = response_model.model_validate(parsed_json)

            # Thành công!
            usage_sum = LLMUsage(
                tokens_in=total_tokens_in,
                tokens_out=total_tokens_out,
                cached_tokens=total_cached,
                cost_usd=round(total_cost, 6),
            )
            return StructuredResult(
                data=validated_obj,
                raw_content=last_raw_content,
                retries=attempt,
                is_valid=True,
                error=None,
                total_usage=usage_sum,
            )

        except (json.JSONDecodeError, ValidationError) as e:
            last_error_message = str(e)

            # Nếu còn lượt retry, đưa lỗi vào prompt cho LLM tự sửa
            if attempt < max_retries:
                retry_instruction = (
                    f"Dữ liệu JSON bạn vừa trả về không hợp lệ theo schema {response_model.__name__}.\n"
                    f"Chi tiết lỗi từ bộ kiểm tra:\n{last_error_message}\n\n"
                    f"Vui lòng sửa lại chính xác các trường trên và chỉ trả về DUY NHẤT một chuỗi JSON hợp lệ."
                )
                current_messages.append({"role": "assistant", "content": res.content})
                current_messages.append({"role": "user", "content": retry_instruction})

    # 3. Quá số lần retry tối đa mà vẫn không hợp lệ -> Báo lỗi an toàn
    usage_sum = LLMUsage(
        tokens_in=total_tokens_in,
        tokens_out=total_tokens_out,
        cached_tokens=total_cached,
        cost_usd=round(total_cost, 6),
    )

    err = ErrorInfo(
        code="validation_failed",
        message=f"LLM không sinh đúng schema sau {max_retries} lần tự sửa. Lỗi cuối: {last_error_message}",
        retryable=False,
    )

    return StructuredResult(
        data=None,
        raw_content=last_raw_content,
        retries=max_retries,
        is_valid=False,
        error=err,
        total_usage=usage_sum,
    )
