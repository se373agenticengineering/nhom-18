"""Unit tests cho LLM wrapper (opsagent.core.llm)."""

import pytest

from opsagent.core.llm import (
    FakeLLMClient,
    build_cached_prompt,
    calculate_cost,
    get_llm,
)


def test_calculate_cost_gemini_3_8_flash():
    # 1,000,000 input tokens = $0.075, 1,000,000 output tokens = $0.30
    cost = calculate_cost("gemini-3.8-flash", tokens_in=1_000_000, tokens_out=1_000_000)
    assert cost == pytest.approx(0.375, rel=1e-3)


def test_calculate_cost_with_cached_tokens():
    # gemini-3.8-flash: 1,000,000 input tokens trong đó 500k cached:
    # 500k non-cached = 0.5 * 0.075 = 0.0375
    # 500k cached = 0.5 * 0.01875 = 0.009375
    # 1,000,000 output = 1.0 * 0.30 = 0.30
    # Tổng = 0.346875
    cost = calculate_cost(
        "gemini-3.8-flash",
        tokens_in=1_000_000,
        tokens_out=1_000_000,
        cached_tokens=500_000,
    )
    assert cost == pytest.approx(0.346875, rel=1e-3)



def test_build_cached_prompt_order():
    static_system = "Bạn là trợ lý điều phối của chuỗi Cà phê Gỗ Mộc."
    static_examples = [
        {"role": "user", "content": "Ví dụ 1"},
        {"role": "assistant", "content": "Trả lời ví dụ 1"},
    ]
    dynamic_user = "Quán Phú Nhuận hết cà phê hạt."

    messages = build_cached_prompt(
        static_system_prompt=static_system,
        dynamic_user_message=dynamic_user,
        static_examples=static_examples,
    )

    # 1 system + 2 examples + 1 user = 4 messages
    assert len(messages) == 4
    # Phần tĩnh đứng đầu
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == static_system
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == "Ví dụ 1"
    assert messages[2]["role"] == "assistant"
    # Phần động đứng cuối cùng
    assert messages[3]["role"] == "user"
    assert messages[3]["content"] == dynamic_user


def test_fake_llm_client_responses():
    client = FakeLLMClient(
        responses=['{"route": "single"}', '{"route": "multi"}'],
        model="test-model",
    )

    # Lần gọi 1
    res1 = client.generate([{"role": "user", "content": "Yêu cầu 1"}])
    assert res1.content == '{"route": "single"}'
    assert res1.usage.tokens_in > 0
    assert len(client.calls) == 1

    # Lần gọi 2
    res2 = client.generate([{"role": "user", "content": "Yêu cầu 2"}])
    assert res2.content == '{"route": "multi"}'
    assert len(client.calls) == 2

    # Lần gọi 3: hết danh sách -> fallback default_response
    res3 = client.generate([{"role": "user", "content": "Yêu cầu 3"}])
    assert res3.content == "{}"


def test_fake_llm_client_raises_exception():
    client = FakeLLMClient(responses=[RuntimeError("Mạng lỗi tạm thời")])

    with pytest.raises(RuntimeError, match="Mạng lỗi tạm thời"):
        client.generate([{"role": "user", "content": "Test lỗi"}])


def test_get_llm_factory():
    llm = get_llm(provider="fake", model="mock-model")
    assert isinstance(llm, FakeLLMClient)
    assert llm.model == "mock-model"
