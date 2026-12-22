"""Sử dụng LLM: tổng hợp token từ trace và API chỉ cho admin."""

import json
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opsagent.api.usage_routes import usage_router
from opsagent.core import usage

ADMIN = {"user_id": "emp_000", "department": "ops", "role": "admin"}
DIRECTOR = {"user_id": "emp_001", "department": "ops", "role": "director"}
STAFF = {"user_id": "emp_017", "department": "ops", "role": "staff"}
DAY = date(2026, 12, 10)


@pytest.fixture
def traces(tmp_path):
    day = tmp_path / "2026-12-10"
    day.mkdir()
    spans = [
        {
            "name": "agent_loop.step",
            "agent": "hr",
            "model": "qwen3.8-flash",
            "tokens_in": 1000,
            "cached_tokens": 400,
            "tokens_out": 50,
            "cost_usd": 0.5,
        },
        {
            "name": "agent_loop.step",
            "agent": "hr",
            "model": "qwen3.8-flash",
            "tokens_in": 200,
            "cached_tokens": 0,
            "tokens_out": 10,
            "cost_usd": 0.1,
        },
        {
            "name": "agent_loop.step",
            "agent": "sop_qa",
            "model": "decision-model",
            "tokens_in": 104,
            "tokens_out": 0,
            "cost_usd": 0.0,
        },
        {"name": "agent_loop.step", "agent": "hr"},  # trace cũ, không có token: bỏ qua
        {"name": "node", "agent": "hr", "tokens_in": 9999},  # không phải span LLM
    ]
    (day / "r1.jsonl").write_text("\n".join(json.dumps(s) for s in spans) + "\nnot-json\n", encoding="utf-8")
    return tmp_path


def test_aggregate_groups_by_model_and_agent(traces):
    r = usage.aggregate(DAY, DAY, root=traces)
    rows = {(i["model"], i["agent"]): i for i in r["items"]}
    assert rows[("qwen3.8-flash", "hr")]["calls"] == 2
    assert rows[("qwen3.8-flash", "hr")]["tokens_in"] == 1200
    assert rows[("qwen3.8-flash", "hr")]["cached_tokens"] == 400
    assert r["totals"]["tokens_out"] == 60
    assert r["totals"]["cache_hit_ratio"] == round(400 / 1304, 4)
    assert r["skipped_spans"] == 1


def test_aggregate_filters_model_and_empty_range(traces):
    r = usage.aggregate(DAY, DAY, root=traces, model="decision-model")
    assert r["totals"]["calls"] == 1 and r["totals"]["cost_usd"] == 0.0
    empty = usage.aggregate(date(2026, 1, 1), date(2026, 1, 1), root=traces)
    assert empty["items"] == [] and empty["totals"]["cache_hit_ratio"] == 0.0


def test_aggregate_rejects_bad_range(traces):
    with pytest.raises(ValueError):
        usage.aggregate(date(2026, 12, 10), date(2026, 12, 9), root=traces)
    with pytest.raises(ValueError):
        usage.aggregate(date(2026, 1, 1), date(2026, 12, 31), root=traces)


def _client(monkeypatch, traces, identity):
    monkeypatch.setenv("OPSAGENT_TRACE_DIR", str(traces))
    app = FastAPI()
    app.include_router(usage_router(lambda request: identity))
    return TestClient(app)


def test_api_admin_reads_report(monkeypatch, traces):
    c = _client(monkeypatch, traces, ADMIN)
    res = c.get("/api/usage", params={"from": "2026-12-10", "to": "2026-12-10"})
    assert res.status_code == 200
    assert res.json()["totals"]["calls"] == 3 and res.json()["query_run_id"].startswith("run_")


@pytest.mark.parametrize("who", [DIRECTOR, STAFF])
def test_api_denies_non_admin(monkeypatch, traces, who):
    c = _client(monkeypatch, traces, who)
    res = c.get("/api/usage", params={"from": "2026-12-10", "to": "2026-12-10"})
    assert res.status_code == 403


def test_api_bad_range_is_422(monkeypatch, traces):
    c = _client(monkeypatch, traces, ADMIN)
    assert c.get("/api/usage", params={"from": "2026-12-10", "to": "2026-12-01"}).status_code == 422


def test_every_llm_call_is_logged_and_counted(monkeypatch, tmp_path):
    """T8: gọi model không qua AgentLoop (chế độ router) vẫn được đếm; client bọc client khác không đếm đôi."""
    from opsagent.core.llm import BaseLLMClient
    from opsagent.core.schemas import LLMResponse, Usage

    monkeypatch.setenv("OPSAGENT_USAGE_LOG", "1")
    monkeypatch.setenv("OPSAGENT_TRACE_DIR", str(tmp_path))

    class Inner(BaseLLMClient):
        provider, model = "openai", "m-inner"

        def generate(self, messages, tools=None, temperature=0.0, response_format=None, channel=None):
            return LLMResponse(content="ok", usage=Usage(tokens_in=10, tokens_out=2, cost_usd=0.01), model=self.model)

    class Outer(BaseLLMClient):
        provider, model = "openai", "m-outer"

        def __init__(self):
            self.inner = Inner()

        def generate(self, messages, tools=None, temperature=0.0, response_format=None, channel=None):
            return self.inner.generate(messages)

    Inner().generate([])
    Outer().generate([])
    token = usage.CURRENT_AGENT.set("hr")
    try:
        Inner().generate([])
    finally:
        usage.CURRENT_AGENT.reset(token)

    today = usage.now_vn().date()
    report = usage.aggregate(today, today, root=tmp_path)
    assert report["totals"]["calls"] == 3
    assert report["totals"]["tokens_in"] == 30
    assert {(i["agent"], i["calls"]) for i in report["items"]} == {("assistant", 2), ("hr", 1)}
    # file nhật ký không bị nhận là một run trong trace
    assert not list(tmp_path.glob("*/*.jsonl"))
