"""Bảng giá DashScope trong DEFAULT_PRICING (trang giá Model Studio, Singapore)."""

import pytest

from opsagent.core.llm import DEFAULT_PRICING, calculate_cost


@pytest.fixture(autouse=True)
def _table_only(monkeypatch):
    for key in ("LLM_PRICE_IN", "LLM_PRICE_OUT", "LLM_PRICE_CACHED"):
        monkeypatch.delenv(key, raising=False)


def test_qwen_flash_price_per_million():
    assert calculate_cost("qwen3.8-flash", 1_000_000, 1_000_000, provider="openai") == pytest.approx(0.62)


def test_decision_model_bills_input_only():
    assert calculate_cost("decision-model", 1_000_000, 0, provider="openai") == pytest.approx(0.042)
    assert DEFAULT_PRICING["decision-model"][1] == 0.0
