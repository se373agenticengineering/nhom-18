"""Unit tests cho LLM wrapper (opsagent.core.llm)."""

from unittest.mock import MagicMock, patch

import pytest

from opsagent.core.llm import (
    FakeLLMClient,
    OpenAILLMClient,
    build_cached_prompt,
    calculate_cost,
    get_llm,
)
from opsagent.core.schemas import Message


def test_calculate_cost_gemini_3_8_flash():
    # 1,000,000 input tokens = $0.075, 1,000,000 output tokens = $0.30
    cost = calculate_cost("gemini-3.8-flash", tokens_in=1_000_000, tokens_out=1_000_000)
    assert cost == pytest.approx(0.375, rel=1e-3)


def test_calculate_cost_with_cached_tokens():
    cost = calculate_cost(
        "gemini-3.8-flash",
        tokens_in=1_000_000,
        tokens_out=1_000_000,
        cached_tokens=500_000,
    )
    assert cost == pytest.approx(0.346875, rel=1e-3)


def test_calculate_cost_local_and_fake_zero():
    cost_fake = calculate_cost("any-model", 1000, 1000, provider="fake")
    cost_local = calculate_cost("qwen2.5:7b", 1000, 1000, provider="local")
    assert cost_fake == 0.0
    assert cost_local == 0.0


def test_calculate_cost_env_override(monkeypatch):
    monkeypatch.setenv("LLM_PRICE_IN", "0.20")
    monkeypatch.setenv("LLM_PRICE_OUT", "0.80")
    monkeypatch.setenv("LLM_PRICE_CACHED", "0.05")

    cost = calculate_cost("custom-model", tokens_in=1_000_000, tokens_out=1_000_000, cached_tokens=500_000)
    # 500k in non-cached = 0.5 * 0.20 = 0.10
    # 500k cached = 0.5 * 0.05 = 0.025
    # 1M out = 1.0 * 0.80 = 0.80
    # Total = 0.925
    assert cost == pytest.approx(0.925, rel=1e-3)


def test_calculate_cost_invalid_env_warns(monkeypatch):
    monkeypatch.setenv("LLM_PRICE_IN", "invalid_number")
    monkeypatch.setenv("LLM_PRICE_OUT", "0.80")

    with pytest.warns(UserWarning, match="Lỗi parse cấu hình đơn giá LLM_PRICE_*"):
        cost = calculate_cost("custom-model", tokens_in=1000, tokens_out=1000)
    assert cost == 0.0


def test_calculate_cost_unknown_model_no_substring_matching():
    # Model lạ có chuỗi 'gemini-3.8' không bị tính theo bảng giá gemini-3.8
    with pytest.warns(UserWarning, match="Chưa cấu hình đơn giá LLM_PRICE_IN/OUT"):
        cost = calculate_cost("custom-gemini-3.8-adapter", tokens_in=1000, tokens_out=1000)
    assert cost == 0.0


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

    assert len(messages) == 4
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == static_system
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == "Ví dụ 1"
    assert messages[2]["role"] == "assistant"
    assert messages[3]["role"] == "user"
    assert messages[3]["content"] == dynamic_user


def test_fake_llm_client_responses():
    client = FakeLLMClient(
        responses=['{"route": "single"}', '{"route": "multi"}'],
        model="test-model",
    )

    res1 = client.generate([{"role": "user", "content": "Yêu cầu 1"}])
    assert res1.content == '{"route": "single"}'
    assert res1.usage.tokens_in > 0
    assert len(client.calls) == 1

    res2 = client.generate([{"role": "user", "content": "Yêu cầu 2"}])
    assert res2.content == '{"route": "multi"}'
    assert len(client.calls) == 2

    res3 = client.generate([{"role": "user", "content": "Yêu cầu 3"}])
    assert res3.content == "{}"


def test_fake_llm_client_tool_calls():
    # Test FakeLLMClient trả về kịch bản tool_calls
    tc_data = {
        "content": None,
        "tool_calls": [
            {"id": "call_123", "name": "get_stock", "args": {"sku": "coffee_bean"}}
        ],
    }
    client = FakeLLMClient(responses=[tc_data])

    msg = Message(role="user", content="Kiểm tra tồn kho")
    res = client.generate([msg])

    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].name == "get_stock"
    assert res.tool_calls[0].args == {"sku": "coffee_bean"}


def test_fake_llm_client_raises_exception():
    client = FakeLLMClient(responses=[RuntimeError("Mạng lỗi tạm thời")])

    with pytest.raises(RuntimeError, match="Mạng lỗi tạm thời"):
        client.generate([{"role": "user", "content": "Test lỗi"}])


def test_get_llm_factory():
    llm = get_llm(provider="fake", model="mock-model")
    assert isinstance(llm, FakeLLMClient)
    assert llm.model == "mock-model"

    # Local LLM không cần API key
    llm_local = get_llm(provider="local")
    assert isinstance(llm_local, OpenAILLMClient)
    assert llm_local.provider == "local"


def test_openai_missing_api_key_raises(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with pytest.raises(ValueError, match="bắt buộc phải cấu hình API key"):
        OpenAILLMClient(provider="openai", api_key="")

    with pytest.raises(ValueError, match="bắt buộc phải cấu hình API key"):
        OpenAILLMClient(provider="gemini", api_key="")


def test_eval_temperature_is_zero(monkeypatch):
    # Test chế độ eval ép temperature = 0
    with patch("openai.OpenAI") as mock_openai_cls:
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_resp = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = "OK"
        mock_choice.message.tool_calls = None
        mock_resp.choices = [mock_choice]
        mock_resp.usage = None
        mock_client.chat.completions.create.return_value = mock_resp

        client = OpenAILLMClient(provider="local", api_key="test-key")

        # 1. channel == "eval"
        client.generate(messages=[{"role": "user", "content": "hi"}], temperature=0.9, channel="eval")
        call_kwargs = mock_client.chat.completions.create.call_args.kwargs
        assert call_kwargs["temperature"] == 0.0

        # 2. OPSAGENT_CHANNEL == "eval"
        monkeypatch.setenv("OPSAGENT_CHANNEL", "eval")
        client.generate(messages=[{"role": "user", "content": "hi"}], temperature=0.7)
        call_kwargs2 = mock_client.chat.completions.create.call_args.kwargs
        assert call_kwargs2["temperature"] == 0.0


def test_openai_client_filters_empty_tool_calls():
    with patch("openai.OpenAI") as mock_openai_cls:
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client
        mock_resp = MagicMock()
        mock_choice = MagicMock()
        mock_choice.message.content = "OK"
        mock_choice.message.tool_calls = None
        mock_resp.choices = [mock_choice]
        mock_resp.usage = None
        mock_client.chat.completions.create.return_value = mock_resp

        client = OpenAILLMClient(provider="local", api_key="test-key")

        # Dict có tool_calls rỗng phải được filter bỏ
        client.generate(
            messages=[{"role": "user", "content": "hi", "tool_calls": []}]
        )
        call_kwargs = mock_client.chat.completions.create.call_args.kwargs
        sent_msg = call_kwargs["messages"][0]
        assert "tool_calls" not in sent_msg


def test_parse_malformed_tool_call_arguments():
    # Khi model trả JSON arguments bị hỏng, wrapper không crash mà lưu chuỗi gốc kèm cờ _parse_error
    with patch("openai.OpenAI") as mock_openai_cls:
        mock_client = MagicMock()
        mock_openai_cls.return_value = mock_client

        mock_tc = MagicMock()
        mock_tc.id = "tc_bad"
        mock_tc.function.name = "broken_tool"
        mock_tc.function.arguments = "{broken json here..."

        mock_choice = MagicMock()
        mock_choice.message.content = None
        mock_choice.message.tool_calls = [mock_tc]

        mock_resp = MagicMock()
        mock_resp.choices = [mock_choice]
        mock_resp.usage = None
        mock_client.chat.completions.create.return_value = mock_resp

        client = OpenAILLMClient(provider="local", api_key="dummy")
        res = client.generate([{"role": "user", "content": "run tool"}])

        assert len(res.tool_calls) == 1
        tc = res.tool_calls[0]
        assert tc.name == "broken_tool"
        assert tc.args.get("_parse_error") is True
        assert tc.args.get("raw") == "{broken json here..."
