import json

import pytest

from opsagent.core.tool_call import ToolDenied, traced_tool_call
from opsagent.core.trace import Tracer, read_trace
from opsagent.policy import audit

CALL = dict(tool="hr_mcp.get_payroll", resource="hr.payroll", action="read", agent="hr")


def _audit_rows(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def test_moi_tool_call_sinh_1_trace_va_1_audit(tmp_path):
    p = tmp_path / "audit.jsonl"
    t = Tracer("r1", root=tmp_path, user_id="emp_017")
    for _ in range(2):
        with traced_tool_call(t, **CALL, input={"emp": 1}, audit_path=p) as span:
            span.set_output({"salary": 10})

    spans = read_trace("r1", tmp_path)
    rows = _audit_rows(p)
    assert len(spans) == len(rows) == 2
    assert spans[0]["kind"] == "tool" and spans[0]["output"] == {"salary": 10}
    assert rows[0]["decision"] == "allow" and rows[0]["user_id"] == "emp_017"
    assert rows[0]["run_id"] == "r1"
    assert audit.verify(p).ok


def test_deny_khong_chay_tool_nhung_van_ghi_du_hai_dong(tmp_path):
    p = tmp_path / "audit.jsonl"
    t = Tracer("r2", root=tmp_path, user_id="emp_001")
    ran = False
    with pytest.raises(ToolDenied):
        with traced_tool_call(t, **CALL, decision="deny", reason="role staff", audit_path=p):
            ran = True
    assert not ran
    (span,) = read_trace("r2", tmp_path)
    (row,) = _audit_rows(p)
    assert span["output"] == {"denied": "role staff"} or "ToolDenied" in span["output"]["error"]
    assert row["decision"] == "deny" and row["reason"] == "role staff"


def test_tool_loi_van_du_hai_dong(tmp_path):
    p = tmp_path / "audit.jsonl"
    t = Tracer("r3", root=tmp_path)
    with pytest.raises(TimeoutError):
        with traced_tool_call(t, **CALL, audit_path=p):
            raise TimeoutError("quá hạn")
    (span,) = read_trace("r3", tmp_path)
    assert "TimeoutError" in span["output"]["error"]
    assert len(_audit_rows(p)) == 1
