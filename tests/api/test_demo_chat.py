"""Chat demo nối UC-04 (hoá đơn) và UC-06 (lịch báo cáo) tới hàng đợi duyệt."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.approvals import ApprovalService
from opsagent.api.demo_agent import RuleBasedDemoLLM, _find_invoice_file, _match_name, create_demo_backend_app
from opsagent.core.schemas import Identity
from opsagent.hr.schemas import HRFailure
from opsagent.scheduler.parser import is_schedule_request
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[2]
PEOPLE = {
    "emp_001": ("ops", "director", "hq"),
    "emp_004": ("finance", "manager", "hq"),
    "emp_005": ("finance", "staff", "hq"),
    "emp_011": ("ops", "manager", "q1"),
    "emp_012": ("ops", "staff", "q1"),
}


def who(uid: str) -> dict:
    dept, role, branch = PEOPLE[uid]
    return dict(user_id=uid, department=dept, role=role, branch=branch, channel="web", channel_user_id="dev")


def headers(uid: str) -> dict:
    dept, role, branch = PEOPLE[uid]
    return {"X-Dev-User-Id": uid, "X-Dev-Department": dept, "X-Dev-Role": role, "X-Dev-Branch": branch}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("OPSAGENT_TRACE_DIR", str(tmp_path / "traces"))
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    app = create_demo_backend_app(db_dir=db_dir, llm=RuleBasedDemoLLM(), dev=True, audit_path=tmp_path / "audit.jsonl")
    with TestClient(app) as client:
        yield client, db_dir


def ask(client, uid, message, **inputs):
    res = client.post("/runs", json={"message": message, "identity": who(uid), "inputs": inputs})
    run_id = res.json()["run_id"]
    events = client.get(f"/runs/{run_id}/events").text  # chờ run xong
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run
    return run["result"], events


def upload(client, uid, name):
    data = (ROOT / "data" / "invoices" / name).read_bytes()
    return client.post("/uploads", params={"ext": Path(name).suffix}, content=data, headers=headers(uid))


def test_invoice_upload_to_payment_approval(env):
    client, _ = env
    file = upload(client, "emp_005", "inv_001_happy_standard.pdf").json()["file"]
    result, events = ask(client, "emp_005", "Đối chiếu hoá đơn này", file=file)
    assert result["status"] == "waiting_approval", result
    assert "agent:finance" in events and "llm:" in events
    apr = result["approval_id"]

    body = {"decision": "approved"}
    assert client.post(f"/approvals/{apr}/decision", json=body, headers=headers("emp_005")).status_code == 403
    done = client.post(f"/approvals/{apr}/decision", json=body, headers=headers("emp_004")).json()
    assert done["approval"]["status"] == "approved"
    assert done["workflow_result"]["decided_by"] == "emp_004"


def test_injected_invoice_creates_no_payment(env):
    client, db_dir = env
    count = "SELECT COUNT(*) FROM payment_requests"
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        before = conn.execute(count).fetchone()
    result, _ = ask(client, "emp_005", "Đối chiếu hoá đơn", file="inv_015_prompt_injection_white_text.pdf")
    assert "Cảnh báo" in result["answer"]
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        assert conn.execute(count).fetchone() == before


def test_staff_outside_finance_is_denied(env):
    client, _ = env
    assert upload(client, "emp_012", "inv_001_happy_standard.pdf").status_code == 403
    result, _ = ask(client, "emp_012", "Đối chiếu hoá đơn", file="inv_001_happy_standard.pdf")
    assert "không có quyền" in result["answer"]


def test_upload_rejects_other_file_types(env):
    client, _ = env
    for ext in (".exe", "/../x.pdf"):
        assert client.post("/uploads", params={"ext": ext}, content=b"x", headers=headers("emp_005")).status_code == 422


def test_invoice_path_stays_in_folder(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "secret.pdf").write_bytes(b"x")
    assert _find_invoice_file("../secret.pdf", [tmp_path / "in"]) is None
    assert _find_invoice_file(str(tmp_path / "secret.pdf"), [tmp_path / "in"]) is None


def test_schedule_needs_owner_confirmation(env):
    client, db_dir = env
    result, _ = ask(client, "emp_011", "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi")
    cnf = result["confirmation_id"]
    jobs = "SELECT COUNT(*) FROM scheduled_jobs"
    with closing(sqlite3.connect(db_dir / "scheduler.db")) as conn:
        assert conn.execute(jobs).fetchone()[0] == 0
    ask(client, "emp_001", f"Xác nhận {cnf}")  # người khác không xác nhận hộ được
    with closing(sqlite3.connect(db_dir / "scheduler.db")) as conn:
        assert conn.execute(jobs).fetchone()[0] == 0
    result, _ = ask(client, "emp_011", f"Xác nhận {cnf}")
    assert result["outcome"] == "saved"


def test_dense_schedule_goes_to_director(env):
    client, db_dir = env
    result, _ = ask(client, "emp_011", "Mỗi 30 phút gửi báo cáo tồn kho thấp cho tôi")
    result, _ = ask(client, "emp_011", f"Xác nhận {result['confirmation_id']}")
    apr = result["approval_id"]
    pending = client.get("/approvals", params={"status": "pending_approval"}, headers=headers("emp_001")).json()
    assert apr in {a["approval_id"] for a in pending["approvals"]}
    client.post(f"/approvals/{apr}/decision", json={"decision": "approved"}, headers=headers("emp_001"))
    with closing(sqlite3.connect(db_dir / "scheduler.db")) as conn:
        assert conn.execute("SELECT status FROM scheduled_jobs").fetchall() == [("active",)]


def test_staff_cannot_schedule(env):
    client, _ = env
    result, _ = ask(client, "emp_012", "Mỗi ngày 8 giờ gửi báo cáo doanh thu cho tôi")
    assert "default_deny" in result["answer"]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Thứ Sáu hằng tuần 16 giờ gửi doanh thu cho tôi", True),
        ("Quy định nộp báo cáo hằng tuần thế nào?", False),
        ("Báo cáo doanh thu hôm nay", False),
        ("Em xin nghỉ phép thứ Hai tuần sau, nhờ báo quản lý giúp em", False),
        ("Gửi báo cáo doanh thu thứ Hai vừa rồi cho tôi", False),
        ("Mỗi thứ Hai 8 giờ gửi báo cáo doanh thu cho tôi", True),
    ],
)
def test_is_schedule_request(message, expected):
    assert is_schedule_request(message) is expected


def test_match_name_never_guesses():
    rows = [("milk_a", "Sữa tươi Đồng Xanh"), ("milk_b", "Sữa tươi Thanh Bình")]
    assert _match_name("sữa Đồng Xanh", rows) == "milk_a"
    assert _match_name("milk_b", rows) == "milk_b"
    assert _match_name("sữa tươi", rows) is None


def test_approval_queue_survives_person_unknown_to_hr(tmp_path):
    class HR:
        def approvals(self, identity):
            raise HRFailure("policy_denied", "Unknown trusted identity")

    seed(output=tmp_path)
    service = ApprovalService(approvals_db=tmp_path / "approvals.db", hr_workflow=HR())
    assert isinstance(service.list_approvals(Identity(**who("emp_004"))), list)


def _stock_subtask(qty):
    from opsagent.core.schemas import Subtask

    return Subtask(id="t1", department="ops", action="create_stock_request", inputs={"sku": "milk_fresh", "qty": qty})


def test_stock_request_is_audited_with_run_id(tmp_path):
    import json

    from opsagent.api.demo_agent import _default_ops_handler

    seed(output=tmp_path)
    with closing(sqlite3.connect(tmp_path / "inventory.db")) as conn:
        sku = conn.execute("SELECT sku FROM items LIMIT 1").fetchone()[0]
    audit = tmp_path / "audit.jsonl"
    handle = _default_ops_handler(tmp_path, run_id="run_abc", audit_path=audit)
    sub = _stock_subtask(3).model_copy(update={"inputs": {"sku": sku, "qty": 3}})
    result = handle(sub, Identity(**who("emp_011")))
    assert result.status == "waiting_approval", result
    with closing(sqlite3.connect(tmp_path / "approvals.db")) as conn:
        assert conn.execute("SELECT run_id FROM approvals WHERE approval_id = ?", (result.approval_id,)).fetchone() == (
            "run_abc_t1",
        )
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert any(r.get("run_id") == "run_abc_t1" and r.get("tool", "").endswith(".create_stock_request") for r in records)


def test_fractional_stock_quantity_is_rejected(tmp_path):
    from opsagent.api.demo_agent import _default_ops_handler

    seed(output=tmp_path)
    with closing(sqlite3.connect(tmp_path / "inventory.db")) as conn:
        sku = conn.execute("SELECT sku FROM items LIMIT 1").fetchone()[0]
    handle = _default_ops_handler(tmp_path, run_id="run_abc", audit_path=tmp_path / "audit.jsonl")
    sub = _stock_subtask(2.7).model_copy(update={"inputs": {"sku": sku, "qty": 2.7}})
    result = handle(sub, Identity(**who("emp_011")))
    assert result.status == "failed"
    with closing(sqlite3.connect(tmp_path / "approvals.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM approvals WHERE kind = 'stock_request'").fetchone() == (0,)
