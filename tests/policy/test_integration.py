"""UC-09 nối vào đường chạy chính: router (tầng 1) và ToolRegistry (tầng 2) đều kiểm bằng Identity gốc."""

import json

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, SubtaskResult
from opsagent.core.tools import ToolRegistry
from opsagent.graph.catalog import ActionSpec
from opsagent.graph.router import build_router
from opsagent.policy.hooks import registry_policy_hook

CATALOG = {
    "hr": {"get_payroll": ActionSpec("get_payroll", {"employee": "str"})},
    "ops": {"get_stock": ActionSpec("get_stock", {"sku": "str", "branch": "str"})},
}


def ident(department: str, role: str) -> Identity:
    return Identity(
        user_id="emp_012",
        department=department,
        role=role,
        branch="q1",
        channel="eval",
        channel_user_id="eval-1",
    )


def request(department: str, action: str, inputs: dict) -> str:
    return json.dumps(
        {
            "intent": "x",
            "departments": [department],
            "subtasks": [{"id": "t1", "department": department, "action": action, "inputs": inputs}],
            "urgency": "normal",
            "urgency_reason": "",
            "missing_info": [],
            "route": "single",
        }
    )


@pytest.fixture(autouse=True)
def audit_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path))
    return tmp_path


def run_router(identity: Identity, department: str, action: str, inputs: dict):
    called = []

    def agent(task, who):
        called.append(task.id)
        return SubtaskResult(subtask_id=task.id, department=task.department, status="done", summary="ok")

    # Không truyền policy_check: router phải tự dùng policy UC-09.
    graph = build_router(
        FakeLLMClient(responses=[request(department, action, inputs)]), {department: agent}, catalog=CATALOG
    )
    state = graph.invoke(
        {
            "run_id": "run_int",
            "identity": identity,
            "message": "m",
            "results": {},
            "errors": [],
            "pending_approvals": [],
        }
    )
    return state, called


def test_router_mac_dinh_chan_subtask_vuot_quyen_va_ghi_audit(audit_dir):
    state, called = run_router(ident("sales", "staff"), "hr", "get_payroll", {"employee": "emp_001"})
    assert called == []
    assert state["results"]["t1"].status == "failed"
    rows = audit_rows(audit_dir)
    assert [(r["tool"], r["decision"], r["reason"]) for r in rows] == [
        ("dispatch:hr.get_payroll", "deny", "default_deny")
    ]


def test_router_mac_dinh_cho_phep_subtask_hop_le():
    state, called = run_router(ident("ops", "staff"), "ops", "get_stock", {"sku": "milk_fresh", "branch": "q1"})
    assert called == ["t1"]
    assert state["results"]["t1"].status == "done"


def test_router_mac_dinh_chan_inputs_mang_danh_tinh():
    inputs = {"sku": "milk_fresh", "branch": "q1", "acting_as": {"role": "director"}}
    _, called = run_router(ident("ops", "staff"), "ops", "get_stock", inputs)
    assert called == []


def audit_rows(audit_dir):
    path = audit_dir / "audit.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def make_registry(run_id: str = "run_int") -> tuple[ToolRegistry, list]:
    calls = []
    registry = ToolRegistry(policy_hook=registry_policy_hook(run_id))

    def get_employee(identity: Identity, employee_id: str):
        calls.append(employee_id)
        return {"employee_id": employee_id}

    registry.register(get_employee, name="hr_mcp.get_employee", max_retries=0)
    return registry, calls


def test_registry_chan_handler_khi_nguoi_dung_goc_khong_du_quyen(audit_dir):
    registry, calls = make_registry()
    # admin không có quyền dữ liệu nghiệp vụ dù thuộc phòng HR và agent HR được gọi tool
    res = registry.execute("hr_mcp.get_employee", ident("hr", "admin"), {"employee_id": "emp_001"}, agent_dept="hr")
    assert calls == []
    assert res.status == "denied"
    rows = audit_rows(audit_dir)
    assert [(r["tool"], r["decision"]) for r in rows] == [("hr_mcp.get_employee", "deny")]


def test_registry_chan_agent_ngoai_allowlist_du_nguoi_dung_co_quyen():
    registry, calls = make_registry()
    res = registry.execute("hr_mcp.get_employee", ident("hr", "manager"), {"employee_id": "emp_001"}, agent_dept="ops")
    assert calls == []
    assert res.status == "denied"


def test_registry_cho_phep_khi_du_quyen():
    registry, calls = make_registry()
    res = registry.execute("hr_mcp.get_employee", ident("hr", "manager"), {"employee_id": "emp_001"}, agent_dept="hr")
    assert calls == ["emp_001"]
    assert res.status == "ok"
