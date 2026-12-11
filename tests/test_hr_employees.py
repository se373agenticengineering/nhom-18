"""Tạo / liệt kê hồ sơ nhân viên qua hr_mcp: chỉ quản lý nhân sự hoặc giám đốc được tạo."""

from pathlib import Path

import pytest

from opsagent.hr.repository import HRRepository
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


def test_hr_manager_creates_employee_with_prorated_leave(tools):
    out = tools.call("create_employee", who(tools, "emp_002"), **NEW)
    assert out["employee_id"] == "emp_016" and out["status"] == "active" and out["annual_days"] == 1
    assert tools.repository.balances("emp_016", 2026)["annual_days"] == "1"
    listed = tools.call("list_employees", who(tools, "emp_002"))["employees"]
    assert any(e["employee_id"] == "emp_016" for e in listed)


@pytest.mark.parametrize("employee_id", ["emp_009", "emp_011", "emp_012"])  # quản lý kho, quản lý quán, nhân viên
def test_non_hr_cannot_create_employee(tools, employee_id):
    out = tools.call("create_employee", who(tools, employee_id), **NEW)
    assert out["error"]["code"] == "policy_denied"


def test_create_employee_validates_and_rejects_duplicates(tools):
    hr = who(tools, "emp_002")
    assert tools.call("create_employee", hr, **{**NEW, "role": "director"})["error"]["code"] == "validation_failed"
    assert tools.call("create_employee", hr, **{**NEW, "branch": "mars"})["error"]["code"] == "validation_failed"
    tools.call("create_employee", hr, **NEW)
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
    assert done.status == "done" and "emp_016" in done.summary
    staff = Identity(**who(tools, "emp_012"))
    denied = handle(Subtask(id="t3", department="hr", action="create_employee", inputs=inputs), staff)
    assert denied.status == "failed" and "Chỉ quản lý nhân sự" in denied.summary


def test_full_year_hire_gets_14_annual_days(tools):
    out = tools.call("create_employee", who(tools, "emp_002"), **{**NEW, "joined_date": "2026-01-05"})
    assert out["annual_days"] == 14
    assert tools.repository.balances(out["employee_id"], 2026)["annual_days"] == "14"
