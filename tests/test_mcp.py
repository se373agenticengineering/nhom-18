"""Khung MCP dùng chung và hr_mcp: schema, ErrorInfo, retry, trace từng lời gọi MCP."""

import json
from pathlib import Path

import pytest

from opsagent.hr.workflow import HRWorkflow
from opsagent.mcp import MCPClient, build_server

ROOT = Path(__file__).resolve().parents[1]
STAFF = {
    "user_id": "emp_012",
    "role": "staff",
    "department": "ops",
    "branch": "q1",
    "channel": "eval",
    "channel_user_id": "test-emp_012",
}


def _spans(trace_dir):
    return [
        json.loads(line)
        for path in Path(trace_dir).rglob("*.jsonl")
        if path.name != "audit.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def test_base_server_exposes_identity_schema_and_safe_errors():
    def echo(identity: dict, value: str) -> dict:
        """Echo a value."""
        if value == "boom":
            raise RuntimeError("secret stack detail")
        return {"value": value, "user": identity["user_id"]}

    records = []
    with MCPClient("demo", build_server("demo", [echo]), on_call=records.append) as client:
        assert client.list_tools() == ["echo"]
        assert client.call("echo", {"identity": STAFF, "value": "hi"}) == {"value": "hi", "user": "emp_012"}
        failed = client.call("echo", {"identity": STAFF, "value": "boom"})
        assert failed["error"]["code"] == "tool_error" and "secret" not in json.dumps(failed)
        assert client.call("echo", {"identity": STAFF, "value": 3})["error"]["code"] == "validation_failed"
    assert records[0]["arguments"]["value"] == "hi" and records[0]["result"]["value"] == "hi"


def test_client_retries_only_retryable_errors_and_never_side_effects():
    calls = []

    def flaky(identity: dict) -> dict:
        """Fail once with a retryable error."""
        calls.append(1)
        return {"error": {"code": "tool_error", "message": "x", "retryable": True}} if len(calls) == 1 else {"ok": 1}

    def write(identity: dict) -> dict:
        """Side-effect tool."""
        calls.append(2)
        return {"error": {"code": "tool_error", "message": "x", "retryable": True}}

    with MCPClient("demo", build_server("demo", [flaky, write]), max_retries=2, no_retry={"write"}) as client:
        assert client.call("flaky", {"identity": STAFF}) == {"ok": 1}
        client.call("write", {"identity": STAFF})
    assert calls == [1, 1, 2]


@pytest.mark.parametrize("transport", ["inproc", "stdio"])
def test_hr_tools_go_through_hr_mcp_and_trace_each_call(tmp_path, transport):
    workflow = HRWorkflow(tmp_path, ROOT / "data/hr", mcp_transport=transport)
    try:
        result = workflow.tools.call("get_leave_balance", STAFF, run_id="run_mcp", employee_id="emp_012", year=2026)
        denied = workflow.tools.call("get_employee", STAFF, run_id="run_mcp", employee_id="emp_001")
    finally:
        workflow.close()
    assert "annual_days" in result
    assert denied["error"]["code"] == "policy_denied"
    mcp = [s for s in _spans(tmp_path / "traces") if s["kind"] == "mcp"]
    assert [s["name"] for s in mcp] == ["hr_mcp.get_leave_balance", "hr_mcp.get_employee"]
    assert mcp[0]["input"] == {"employee_id": "emp_012", "year": 2026}
    assert mcp[0]["output"] == result and mcp[0]["user_id"] == "emp_012"
    assert mcp[1]["output"]["error"]["code"] == "policy_denied"
    # Server vẫn ghi span tool và audit cho từng lần chạy (policy tầng 2 phía server).
    assert any(s["kind"] == "tool" and s["name"] == "get_employee" for s in _spans(tmp_path / "traces"))
    audit = (tmp_path / "traces/audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["decision"] for line in audit][-2:] == ["allow", "deny"]
