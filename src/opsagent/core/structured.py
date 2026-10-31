"""Module xử lý Structured Output và vòng lặp tự sửa lỗi (Self-correction Loop).

Tuân thủ yêu cầu Issue #14:
- Ép kiểu JSON sang Schema Pydantic chỉ định.
- Vòng tự sửa tối đa 2 lần (max_retries=2), đưa lỗi của validator vào prompt bằng tiếng Anh.
- Bắt ngoại lệ từ `llm.generate` (timeout, lỗi mạng) trả về `StructuredResult` có `ErrorInfo(code="tool_timeout"/"internal", retryable=True)`, không làm sập app.
- Cộng dồn tokens, chi phí qua các lần thử để ghi nhận vào trace.
- Khi vượt quá số lần thử, trả về lỗi có cấu trúc (ErrorInfo), không làm sập app.
"""

from __future__ import annotations

import json
import re
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field, ValidationError

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import ErrorInfo, Usage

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
    total_usage: Usage = Field(default_factory=Usage)


def generate_structured(
    llm: BaseLLMClient,
    messages: list[dict[str, str]],
    response_model: type[T],
    max_retries: int = 2,
    temperature: float = 0.0,
    channel: str | None = None,
) -> StructuredResult[T]:
    """Sinh dữ liệu có cấu trúc từ LLM kèm vòng lặp tự sửa lỗi tối đa `max_retries` lần."""
    current_messages = [dict(m) for m in messages]

    accumulated_usage = Usage()
    last_raw_content = ""
    last_error_message = ""

    for attempt in range(max_retries + 1):
        # 1. Gọi LLM có bảo vệ lỗi kết nối/timeout
        try:
            res = llm.generate(
                messages=current_messages,
                temperature=temperature,
                response_format={"type": "json_object"},
                channel=channel,
            )
        except Exception as e:
            # Bắt ngoại lệ từ provider để không làm sập ứng dụng
            err_code = "tool_timeout" if "timeout" in str(e).lower() else "internal"
            return StructuredResult(
                data=None,
                raw_content=last_raw_content,
                retries=attempt,
                is_valid=False,
                error=ErrorInfo(
                    code=err_code,
                    message=f"LLM generation failed: {str(e)}",
                    retryable=True,
                ),
                total_usage=accumulated_usage,
            )

        last_raw_content = res.content or ""
        accumulated_usage = accumulated_usage.add(res.usage)

        # 2. Kiểm tra định dạng JSON và Validate qua Pydantic
        clean_text = extract_json_str(last_raw_content)
        try:
            # Thử parse JSON
            parsed_json = json.loads(clean_text)
            # Thử validate qua model
            validated_obj = response_model.model_validate(parsed_json)

            # Thành công!
            return StructuredResult(
                data=validated_obj,
                raw_content=last_raw_content,
                retries=attempt,
                is_valid=True,
                error=None,
                total_usage=accumulated_usage,
            )

        except (json.JSONDecodeError, ValidationError) as e:
            last_error_message = str(e)

            # Nếu còn lượt retry, đưa lỗi vào prompt bằng tiếng Anh cho LLM tự sửa
            if attempt < max_retries:
                retry_instruction = (
                    f"The previous output is not a valid JSON conforming to the schema '{response_model.__name__}'.\n"
                    f"Validation error details:\n{last_error_message}\n\n"
                    f"Please correct the errors and return ONLY a single valid JSON object."
                )
                current_messages.append({"role": "assistant", "content": last_raw_content})
                current_messages.append({"role": "user", "content": retry_instruction})

    # 3. Quá số lần retry tối đa mà vẫn không hợp lệ -> Báo lỗi an toàn
    err = ErrorInfo(
        code="validation_failed",
        message=f"LLM failed to output valid schema after {max_retries} self-correction attempts. Last error: {last_error_message}",
        retryable=False,
    )

    return StructuredResult(
        data=None,
        raw_content=last_raw_content,
        retries=max_retries,
        is_valid=False,
        error=err,
        total_usage=accumulated_usage,
    )
