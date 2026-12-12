"""Tạo / liệt kê hồ sơ nhân viên qua hr_mcp: chỉ quản lý nhân sự hoặc giám đốc được tạo."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from opsagent.core.schemas import Identity
from opsagent.hr.repository import HRRepository
from opsagent.hr.schemas import HRFailure
from opsagent.hr.tools import HRTools

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def tools(tmp_path):
    repo = HRRepository(tmp_path / "hr.db", ROOT / "data/hr")
    repo.seed()
    return HRTools(repo)


def who(tools, employee_id):
    e = tools.repository.employee(employee_id)
    return {
        "user_id": employee_id,
        **{k: e[k] for k in ("department", "role", "branch")},
        "channel": "web",
        "channel_user_id": "t",
    }


NEW = {
    "full_name": "Nhân vật Lan Mộc",
    "department": "ops",
    "role": "staff",
    "branch": "q1",
    "joined_date": "2026-12-15",
}


def decide(tools, director_or_other, request_id, decision):
    return tools.call(
        "decide_employee_request", who(tools, director_or_other), request_id=request_id, decision=decision
    )


def create_and_approve(tools, fields):
    """Quản lý tạo yêu cầu; giám đốc (emp_001) duyệt. Trả về kết quả duyệt."""
    req = tools.call("create_employee", who(tools, "emp_002"), **fields)
    assert req["status"] == "pending_approval" and req["approver_user_id"] == "emp_001"
    return decide(tools, "emp_001", req["request_id"], "approved")


def test_create_employee_waits_for_director_then_writes(tools):
    req = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    assert req["status"] == "pending_approval"
    with pytest.raises(HRFailure):
        tools.repository.employee("emp_016")
    done = decide(tools, "emp_001", req["request_id"], "approved")
    assert done["status"] == "approved" and done["employee_id"] == "emp_016" and done["annual_days"] == 1
    assert done["employee_status"] == "active"
    assert tools.repository.balances("emp_016", 2026)["annual_days"] == "1"
    listed = tools.call("list_employees", who(tools, "emp_002"))["employees"]
    assert any(e["employee_id"] == "emp_016" for e in listed)


def test_rejected_request_writes_nothing(tools):
    req = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    out = decide(tools, "emp_001", req["request_id"], "rejected")
    assert out["status"] == "rejected"
    assert all(e["name"] != NEW["full_name"] for e in tools.call("list_employees", who(tools, "emp_001"))["employees"])


def test_only_designated_director_can_decide(tools):
    req = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    other = decide(tools, "emp_002", req["request_id"], "approved")
    assert other["error"]["code"] == "policy_denied"


@pytest.mark.parametrize("employee_id", ["emp_009", "emp_011", "emp_012"])  # quản lý kho, quản lý quán, nhân viên
def test_non_hr_cannot_create_employee(tools, employee_id):
    out = tools.call("create_employee", who(tools, employee_id), **NEW)
    assert out["error"]["code"] == "policy_denied"


def test_create_employee_validates_and_rejects_duplicates(tools):
    hr = who(tools, "emp_002")
    assert tools.call("create_employee", hr, **{**NEW, "role": "director"})["error"]["code"] == "validation_failed"
    assert tools.call("create_employee", hr, **{**NEW, "branch": "mars"})["error"]["code"] == "validation_failed"
    create_and_approve(tools, NEW)
    assert tools.call("create_employee", hr, **NEW)["error"]["code"] == "validation_failed"


def test_staff_only_lists_self(tools):
    listed = tools.call("list_employees", who(tools, "emp_012"))["employees"]
    assert [e["employee_id"] for e in listed] == ["emp_012"]


def test_hr_agent_handler_creates_employee_and_asks_for_missing_fields(tools):
    from types import SimpleNamespace

    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Identity, Subtask

    handle = _default_hr_handler(SimpleNamespace(tools=tools))
    hr = Identity(**who(tools, "emp_002"))
    ask = handle(Subtask(id="t1", department="hr", action="create_employee", inputs={"name": "Nhân vật Mai Mộc"}), hr)
    assert ask.status == "failed" and "phòng ban" in ask.summary
    inputs = {"name": "Nhân vật Mai Mộc", "department": "ops", "role": "staff", "branch": "q3"}
    done = handle(Subtask(id="t2", department="hr", action="create_employee", inputs=inputs), hr)
    assert done.status == "done" and "chờ emp_001 duyệt" in done.summary
    staff = Identity(**who(tools, "emp_012"))
    denied = handle(Subtask(id="t3", department="hr", action="create_employee", inputs=inputs), staff)
    assert denied.status == "failed" and "Chỉ quản lý nhân sự" in denied.summary


def test_full_year_hire_gets_14_annual_days(tools):
    out = create_and_approve(tools, {**NEW, "joined_date": "2026-01-05"})
    assert out["annual_days"] == 14
    assert tools.repository.balances(out["employee_id"], 2026)["annual_days"] == "14"


def test_queue_shows_request_to_director_and_decides_through_approvals(tools):
    from opsagent.api.approvals import ApprovalService

    req = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    hr = SimpleNamespace(repository=tools.repository, approvals=lambda i: [])
    svc = ApprovalService(hr_workflow=hr, audit_path=None)
    listed = svc.list_approvals(Identity(**who(tools, "emp_001")), kind="employee_request")
    assert [i["approval_id"] for i in listed] == [req["request_id"]]
    out = svc.decide(Identity(**who(tools, "emp_001")), req["request_id"], "approved", "ok")
    assert out["approval"]["status"] == "approved" and out["transitioned"] is True
    assert tools.repository.balances(out["approval"]["employee_id"], 2026)["annual_days"] == "1"


def test_employee_request_decision_is_audited_as_manual(tools, tmp_path):
    """Duyệt hoặc từ chối hồ sơ nhân viên trên màn Phê duyệt phải để lại dòng audit via=manual."""
    from opsagent.api.approvals import ApprovalService, ApprovalServiceError
    from opsagent.policy import audit

    log = tmp_path / "audit.jsonl"
    hr = SimpleNamespace(repository=tools.repository, approvals=lambda i: [])
    svc = ApprovalService(hr_workflow=hr, audit_path=log)
    first = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    with pytest.raises(ApprovalServiceError):  # người không phải giám đốc bị từ chối, vẫn có dấu vết
        svc.decide(Identity(**who(tools, "emp_002")), first["request_id"], "approved", "")
    svc.decide(Identity(**who(tools, "emp_001")), first["request_id"], "approved", "ok")
    rows = audit.query(path=log)
    assert [(r["user_id"], r["decision"]) for r in rows] == [("emp_002", "deny"), ("emp_001", "allow")]
    assert {audit.record_via(r) for r in rows} == {"manual"}
    assert all(r["resource"] == "approval.employee_request" for r in rows)
    assert audit.verify(log).ok


def test_two_pending_requests_same_name_second_approval_is_refused(tools):
    first = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    second = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    assert first["status"] == second["status"] == "pending_approval"
    assert decide(tools, "emp_001", first["request_id"], "approved")["status"] == "approved"
    out = decide(tools, "emp_001", second["request_id"], "approved")
    assert out["error"]["code"] == "validation_failed"
    names = [
        e for e in tools.call("list_employees", who(tools, "emp_001"))["employees"] if e["name"] == NEW["full_name"]
    ]
    assert len(names) == 1


def test_queue_item_shows_who_is_hired(tools):
    req = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    item = next(
        i for i in tools.repository.employee_requests(who(tools, "emp_001")) if i["approval_id"] == req["request_id"]
    )
    assert (
        NEW["full_name"] in item["title"]
        and "ops" in item["title"]
        and "staff" in item["title"]
        and "q1" in item["title"]
    )
