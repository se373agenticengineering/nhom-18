"""HR integration: actual tools, agent, persistent graph and guarded updates."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from opsagent.hr.agent import HRAgent
from opsagent.hr.workflow import HRWorkflow

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data/hr"
SUBMITTED = "2026-10-31T09:00:00+07:00"
MESSAGE = "Cho em nghỉ phép năm ngày 02/11/2026."


def identity(user="emp_012", role="staff", department="ops", branch="q1"):
    return {
        "user_id": user,
        "role": role,
        "department": department,
        "branch": branch,
        "channel": "eval",
        "channel_user_id": "test-" + user,
    }


STAFF = identity()
MANAGER = identity("emp_011", "manager")
HR = identity("emp_002", "manager", "hr", "hq")


@pytest.fixture
def workflow(tmp_path):
    value = HRWorkflow(tmp_path, FIXTURES)
    yield value
    value.close()


def count_updates(workflow):
    with workflow.repository.connect() as db:
        return db.execute("SELECT count(*) FROM leave_updates").fetchone()[0]


def test_phase1_proposal_calls_tools_and_skill_without_writing(workflow):
    result = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert result["status"] == "done"
    assert result["output"]["mode"] == "offline_deterministic"
    assert result["output"]["recommendation"] == "recommend_approve"
    assert result["approval_id"] is None
    assert count_updates(workflow) == 0
    traces = list((workflow.data_dir / "traces").glob(f"*/{result['run_id']}.jsonl"))
    events = [
        json.loads(line) for line in traces[0].read_text(encoding="utf-8").splitlines()
    ]
    assert {"get_employee", "get_leave_balance", "get_shift_schedule"} <= {
        e["name"] for e in events if e["kind"] == "tool"
    }
    assert any(
        e["kind"] == "skill" and e["output"]["version"] == "1.0.0" for e in events
    )
    assert any(
        e["name"] == "validate_output" and e["output"]["status"] == "PASS"
        for e in events
    )


CASES = [
    yaml.safe_load(p.read_text(encoding="utf-8"))
    for p in sorted((ROOT / "evals/cases/UC-03").glob("*.yaml"))
]


@pytest.mark.parametrize(
    "case", [c for c in CASES if "request_id" in c["input"]], ids=lambda c: c["id"]
)
def test_all_authored_leave_cases_execute_agent(workflow, case):
    result = workflow.review(
        case["identity"], case["input"]["message"], case["input"]["submitted_at"]
    )
    assert result["error"] is None
    for key in [
        "date_from",
        "date_to",
        "leave_type",
        "session",
        "requested_days",
        "recommendation",
        "missing_info",
    ]:
        assert result["output"][key] == case["expected"][key], key
    assert count_updates(workflow) == 0


def test_timeout_and_service_error_never_invent_balances(workflow, monkeypatch):
    workflow.tools.timeout = 0.005
    workflow.tools.max_retries = 0
    original = workflow.tools.handlers["get_leave_balance"]

    def slow(*args, **kwargs):
        time.sleep(0.03)
        return original(*args, **kwargs)

    monkeypatch.setitem(workflow.tools.handlers, "get_leave_balance", slow)
    timed = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert timed["error"]["code"] == "tool_timeout"
    assert "balance_before" not in timed["output"]
    assert count_updates(workflow) == 0

    def broken(*args, **kwargs):
        raise RuntimeError("secret database detail")

    monkeypatch.setitem(workflow.tools.handlers, "get_leave_balance", broken)
    failed = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert failed["error"]["code"] == "tool_error"
    assert "secret" not in failed["error"]["message"]


def test_spoofed_identity_fails_and_false_trigger_does_not_load_skill(workflow):
    spoofed = workflow.review(dict(STAFF, role="director"), MESSAGE, SUBMITTED)
    assert spoofed["error"]["code"] == "policy_denied"
    assert not HRAgent.matches_skill("Rà soát bảng chấm công cuối tuần")
    assert not HRAgent.matches_skill("Đọc hóa đơn và tính lương")
    assert HRAgent.matches_skill("Em xin nghỉ không lương ngày mai")
    irrelevant = workflow.review(STAFF, "Tính lương giúp tôi", SUBMITTED)
    assert irrelevant["error"]["code"] == "validation_failed"


class FakeLLM:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = 0

    def generate(self, messages, temperature=0, response_format=None):
        assert "<untrusted_data>" in messages[1]["content"]
        self.calls += 1
        return SimpleNamespace(
            content=next(self.outputs), usage={"input_tokens": 10, "output_tokens": 5}
        )


def test_optional_llm_extraction_repairs_at_most_twice(workflow):
    valid = json.dumps(
        {
            "date_from": "2026-11-02",
            "date_to": "2026-11-02",
            "leave_type": "annual",
            "session": "full_day",
            "missing_info": [],
        }
    )
    model = FakeLLM(["not JSON", '{"unexpected":true}', valid])
    agent = HRAgent(workflow.tools, llm=model)
    result = agent.review(STAFF, MESSAGE, SUBMITTED, "run_llm")
    assert result["recommendation"] == "recommend_approve"
    assert result["mode"] == "injected_llm"
    assert model.calls == 3


def test_provider_error_is_reported_without_secret_details(workflow):
    class BrokenModel:
        def generate(self, *args, **kwargs):
            raise RuntimeError("secret-token-provider-error")

    failed = HRAgent(workflow.tools, llm=BrokenModel()).review(
        STAFF, MESSAGE, SUBMITTED, "run_provider_error"
    )
    assert failed["error"]["code"] == "tool_error"
    assert "secret" not in failed["error"]["message"]
    model = FakeLLM(["invalid"] * 3)
    failed = HRAgent(workflow.tools, llm=model).review(
        STAFF, MESSAGE, SUBMITTED, "run_llm_failed"
    )
    assert failed["error"]["code"] == "validation_failed"
    assert model.calls == 3


def test_missing_weekday_schedule_needs_information_not_rejection(workflow):
    result = workflow.review(
        STAFF, "Em xin nghỉ phép năm ngày 16/11/2026.", SUBMITTED, request_approval=False
    )
    assert result["status"] == "done"
    assert result["output"]["recommendation"] == "needs_info"
    assert result["output"]["missing_info"] == ["shift_schedule"]
    assert result["output"]["requested_days"] is None
    assert result["approval_id"] is None
    assert count_updates(workflow) == 0
