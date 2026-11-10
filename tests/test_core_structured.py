"""Unit tests cho structured output và vòng tự sửa lỗi (opsagent.core.structured)."""

from unittest.mock import MagicMock

import openai
from pydantic import BaseModel

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Message, OpsRequest
from opsagent.core.structured import extract_json_str, generate_structured


class SimpleStockQuery(BaseModel):
    sku: str
    branch: str
    quantity: int


def test_extract_json_str():
    # Markdown có ```json ... ```
    text1 = "```json\n{\"name\": \"Vinamilk\"}\n```"
    assert extract_json_str(text1) == '{"name": "Vinamilk"}'

    # Markdown không có chữ json: ``` ... ```
    text2 = "```\n{\"name\": \"TH\"}\n```"
    assert extract_json_str(text2) == '{"name": "TH"}'

    # Chuỗi JSON thuần
    text3 = '{"name": "Gỗ Mộc"}'
    assert extract_json_str(text3) == '{"name": "Gỗ Mộc"}'


def test_generate_structured_success_first_try():
    fake_json = '{"sku": "milk_fresh", "branch": "q3", "quantity": 50}'
    llm = FakeLLMClient(responses=[fake_json], model="gemini-3.8-flash")

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Kiểm tra 50 hộp sữa ở Q3"}],
        response_model=SimpleStockQuery,
        max_retries=2,
    )

    assert result.is_valid is True
    assert result.retries == 0
    assert result.error is None
    assert result.data.sku == "milk_fresh"
    assert result.data.quantity == 50
    assert result.total_usage.tokens_in > 0


def test_generate_structured_with_message_objects():
    fake_json = '{"sku": "coffee_beans", "branch": "q1", "quantity": 10}'
    llm = FakeLLMClient(responses=[fake_json], model="gemini-3.8-flash")

    msg = Message(role="user", content="Lấy 10kg cà phê")
    result = generate_structured(
        llm=llm,
        messages=[msg],
        response_model=SimpleStockQuery,
    )

    assert result.is_valid is True
    assert result.data.sku == "coffee_beans"
    # Kiểm tra tin nhắn gửi đến LLM client vẫn là kiểu Message
    sent_messages = llm.calls[0]["messages"]
    assert isinstance(sent_messages[0], Message)
    assert sent_messages[0].tool_calls == []


def test_generate_structured_with_markdown_fences():
    fake_json = '```json\n{"sku": "coffee_beans", "branch": "binh_thanh", "quantity": 20}\n```'
    llm = FakeLLMClient(responses=[fake_json], model="gemini-3.8-flash")

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Kiểm tra cà phê"}],
        response_model=SimpleStockQuery,
    )

    assert result.is_valid is True
    assert result.data.sku == "coffee_beans"


def test_generate_structured_self_correct_on_second_try():
    # Lần 1: JSON sai (thiếu trường bắt buộc "quantity" và sai kiểu)
    bad_json = '{"sku": "milk_fresh", "branch": "q1"}'
    # Lần 2: LLM nhận được thông báo lỗi validator bằng tiếng Anh và sửa lại đúng
    good_json = '{"sku": "milk_fresh", "branch": "q1", "quantity": 100}'

    llm = FakeLLMClient(responses=[bad_json, good_json], model="gemini-3.8-flash")

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "100 hộp sữa ở Q1"}],
        response_model=SimpleStockQuery,
        max_retries=2,
    )

    # Đạt kết quả hợp lệ sau 1 lần tự sửa (retries = 1)
    assert result.is_valid is True
    assert result.retries == 1
    assert result.data.quantity == 100
    assert result.error is None

    # Kiểm tra LLM đã được gọi 2 lần
    assert len(llm.calls) == 2
    # Prompt lần 2 phải chứa chỉ dẫn bằng tiếng Anh kèm lỗi validator
    retry_prompt = llm.calls[1]["messages"][-1].content
    assert "The previous output is not a valid JSON" in retry_prompt
    assert "Field required" in retry_prompt or "quantity" in retry_prompt

    # Chi phí và token được cộng dồn của cả 2 lần
    assert result.total_usage.tokens_in > 0


def test_generate_structured_fails_after_max_retries():
    # Cả 3 lần gọi (1 lần chính + 2 lần retry) đều trả về JSON sai
    bad1 = '{"sku": "bad1"}'
    bad2 = '{"sku": "bad2"}'
    bad3 = '{"invalid_json": true}'

    llm = FakeLLMClient(responses=[bad1, bad2, bad3], model="gemini-3.8-flash")

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Test thất bại"}],
        response_model=SimpleStockQuery,
        max_retries=2,
    )

    # Không crash, trả về is_valid = False kèm ErrorInfo
    assert result.is_valid is False
    assert result.data is None
    assert result.retries == 2
    assert result.error is not None
    assert result.error.code == "validation_failed"
    assert "after 2 self-correction attempts" in result.error.message

    # Đảm bảo đã thử đủ 3 lần
    assert len(llm.calls) == 3


def test_generate_structured_catches_llm_exception():
    # LLM bị timeout -> không crash app, trả về ErrorInfo code=tool_timeout và retryable
    llm = FakeLLMClient(responses=[TimeoutError("Network timeout during LLM call")])

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Gọi LLM bị lỗi mạng"}],
        response_model=SimpleStockQuery,
    )

    assert result.is_valid is False
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "tool_timeout"
    assert result.error.retryable is True
    assert "Network timeout" in result.error.message


def test_generate_structured_catches_openai_timeout_error():
    # Kiểm tra với openai.APITimeoutError
    err = openai.APITimeoutError(request=MagicMock())
    llm = FakeLLMClient(responses=[err])

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Test openai APITimeoutError"}],
        response_model=SimpleStockQuery,
    )

    assert result.is_valid is False
    assert result.error is not None
    assert result.error.code == "tool_timeout"
    assert result.error.retryable is True


def test_generate_structured_with_ops_request_cycle_detection():
    # Kiểm tra tự sửa với model phức tạp OpsRequest:
    # Lần 1: Bị vòng lặp phụ thuộc (t1 -> t2 và t2 -> t1)
    cyclic_req = """{
        "intent": "Việc lặp",
        "departments": ["ops", "finance"],
        "subtasks": [
            {"id": "t1", "department": "ops", "action": "a1", "depends_on": ["t2"]},
            {"id": "t2", "department": "finance", "action": "a2", "depends_on": ["t1"]}
        ],
        "route": "multi"
    }"""

    # Lần 2: Sửa thành DAG hợp lệ (t1 chạy trước, t2 phụ thuộc t1)
    valid_req = """{
        "intent": "Việc chuẩn",
        "departments": ["ops", "finance"],
        "subtasks": [
            {"id": "t1", "department": "ops", "action": "a1", "depends_on": []},
            {"id": "t2", "department": "finance", "action": "a2", "depends_on": ["t1"]}
        ],
        "route": "multi"
    }"""

    llm = FakeLLMClient(responses=[cyclic_req, valid_req], model="gemini-3.8-flash")

    result = generate_structured(
        llm=llm,
        messages=[{"role": "user", "content": "Tạo yêu cầu 2 phòng ban"}],
        response_model=OpsRequest,
        max_retries=2,
    )

    assert result.is_valid is True
    assert result.retries == 1
    assert len(result.data.subtasks) == 2
