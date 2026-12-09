"""Kiểm thử thống nhất schema approvals.db (§3.1), quyền người nhận UC-06 (§3.3) và phân quyền biên (§3.4)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.core.schemas import Identity
from opsagent.finance.workflow import FinanceWorkflow
from opsagent.policy import audit
from opsagent.policy.engine import check_payroll_scope, is_branch_scoped, resolve_branch_scope
from opsagent.scheduler import cron
from opsagent.scheduler.service import ScheduleService
from opsagent.scheduler.store import ApprovalStore
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 10, 28, 9, 0, tzinfo=cron.TZ)


def _ident(user_id: str, department: str, role: str, branch: str) -> Identity:
    return Identity(
        user_id=user_id,
        department=department,
        role=role,
        branch=branch,
        channel="web",
        channel_user_id=f"web-{user_id}",
    )


def test_seeded_approvals_db_and_approval_service_resume_activates_job(tmp_path: Path) -> None:
    """§3.1: Tạo job 30 phút trên `approvals.db` do `seed.py` tạo, duyệt qua `ApprovalService` → job `active`."""
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    audit_path = tmp_path / "audit.jsonl"

    manager = _ident("emp_011", "ops", "manager", "q1")
    director = _ident("emp_001", "ops", "director", "hq")

    schedule = ScheduleService(db_dir, audit_path=audit_path, trace_root=tmp_path / "traces", clock=lambda: NOW)
    proposal = schedule.propose(manager, "Cứ 30 phút gửi báo cáo tồn kho dưới mức cho tôi")
    assert proposal.outcome == "needs_confirmation"
    assert proposal.job is not None and proposal.job.status == "pending_approval"

    pending = schedule.confirm(manager, proposal.confirmation_id)
    assert pending.outcome == "pending_approval"
    assert pending.approval_id and pending.job is not None

    apr_service = ApprovalService(
        approvals_db=db_dir / "approvals.db",
        schedule_service=schedule,
        audit_path=audit_path,
    )
    items = apr_service.list_approvals(director, status="pending_approval", kind="scheduled_job")
    assert any(a["approval_id"] == pending.approval_id for a in items)

    res = apr_service.decide(director, pending.approval_id, "approved", "Đồng ý chạy 30 phút")
    assert res["approval"]["status"] == "approved"
    assert res["transitioned"] is True

    updated_job = schedule.store.get(pending.job.job_id)
    assert updated_job is not None and updated_job.status == "active"
    assert audit.verify(audit_path).ok


def test_legacy_six_column_approvals_table_still_works(tmp_path: Path) -> None:
    """Tương thích ngược bảng `approvals` 6 cột (`body`) cũ."""
    legacy_db = tmp_path / "approvals.db"
    with closing(sqlite3.connect(legacy_db)) as conn:
        conn.execute(
            "CREATE TABLE approvals ("
            "approval_id TEXT PRIMARY KEY, kind TEXT NOT NULL, requested_by TEXT NOT NULL, "
            "approver_user_id TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL)"
        )
        conn.commit()
    schedule = ScheduleService(
        tmp_path, audit_path=tmp_path / "audit.jsonl", trace_root=tmp_path / "t", clock=lambda: NOW
    )
    manager = _ident("emp_011", "ops", "manager", "q1")
    proposal = schedule.propose(manager, "Cứ 10 phút gửi báo cáo tồn kho thấp cho tôi")
    pending = schedule.confirm(manager, proposal.confirmation_id)
    assert pending.outcome == "pending_approval"
    store = ApprovalStore(legacy_db)
    loaded = store.get(pending.approval_id)
    assert loaded is not None and loaded.kind == "scheduled_job"


def test_recipient_permission_and_branch_scope_enforced_at_job_creation(tmp_path: Path) -> None:
    """§3.3 (#144): Chặn tạo job gửi nhóm số liệu hoặc phạm vi chi nhánh vượt quyền người nhận khác chủ job."""
    audit_path = tmp_path / "audit.jsonl"
    schedule = ScheduleService(tmp_path, audit_path=audit_path, trace_root=tmp_path / "t", clock=lambda: NOW)

    director = _ident("emp_001", "ops", "director", "hq")
    q1_manager = _ident("emp_011", "ops", "manager", "q1")

    # Giám đốc gửi `payables_due` cho nhân viên kho/quán `emp_012` (ops/staff) -> bị chặn + audit deny
    res_metric = schedule.schedule_job(director, "0 8 * * 1", ["emp_012"], ["payables_due"])
    assert (res_metric["outcome"], res_metric["reason"]) == ("rejected", "recipient_not_allowed")

    # Giám đốc (toàn chuỗi) gửi `stock_below_min` cho `emp_012` (branch-scoped q1) -> bị chặn do vượt phạm vi chi nhánh
    res_branch = schedule.schedule_job(director, "0 8 * * 1", ["emp_012"], ["stock_below_min"])
    assert (res_branch["outcome"], res_branch["reason"]) == ("rejected", "recipient_not_allowed")

    # Quản lý q1 gửi `stock_below_min` cho nhân viên q3 (`emp_017`) -> bị chặn do khác chi nhánh
    res_other_branch = schedule.schedule_job(q1_manager, "0 8 * * 1", ["emp_017"], ["stock_below_min"])
    assert (res_other_branch["outcome"], res_other_branch["reason"]) == ("rejected", "recipient_not_allowed")

    # Quản lý q1 gửi `stock_below_min` cho nhân viên q1 (`emp_012`) -> hợp lệ
    res_ok = schedule.schedule_job(q1_manager, "0 8 * * 1", ["emp_012"], ["stock_below_min"])
    assert res_ok["outcome"] == "needs_confirmation"

    rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert [r["reason"] for r in rows] == ["recipient_not_allowed", "recipient_not_allowed", "recipient_not_allowed"]
    assert all(r["decision"] == "deny" for r in rows)
    assert audit.verify(audit_path).ok


def test_self_approval_denied_even_for_director(tmp_path: Path) -> None:
    """§3.4 (UC09-007): Không cho phép tự duyệt `payment_request` hoặc `scheduled_job` kể cả là director."""
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    audit_path = tmp_path / "audit.jsonl"
    director = _ident("emp_001", "ops", "director", "hq")

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        conn.execute(
            "INSERT INTO approvals "
            "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
            "status, created_at, decided_at, decision_note) "
            "VALUES ('apr_self_pay', 'run_self', 'payment_request', 'Tự tạo lệnh chi', '{}', "
            "'emp_001', 'emp_001', 'pending_approval', '2026-10-28T09:00:00+07:00', NULL, NULL)"
        )
        conn.commit()

    apr_svc = ApprovalService(approvals_db=db_dir / "approvals.db", audit_path=audit_path)
    with pytest.raises(ApprovalServiceError) as exc:
        apr_svc.decide(director, "apr_self_pay", "approved", "Tự duyệt")
    assert exc.value.code == "policy_denied"
    assert "self_approval_denied" in exc.value.message
    assert exc.value.status_code == 403

    rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["decision"] == "deny" and rows[-1]["reason"] == "self_approval_denied"
    assert audit.verify(audit_path).ok


def test_finance_workflow_blocks_director_self_approval(tmp_path: Path) -> None:
    """§3.4: `FinanceWorkflow.resume` chặn giám đốc tự duyệt hoá đơn > 20 triệu do chính mình chạy."""
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = '9999000222' WHERE tax_code = '0000000002'")
        conn.commit()

    director = _ident("emp_001", "ops", "director", "hq")
    wf = FinanceWorkflow(
        tmp_path / "uc04",
        ledger_db=db_dir / "ledger.db",
        approvals_db=db_dir / "approvals.db",
        audit_path=tmp_path / "audit.jsonl",
    )
    wf.repository.sync_procurement_yaml(ROOT / "data" / "company" / "procurement.yaml")
    try:
        res = wf.run(
            director,
            ROOT / "data" / "invoices" / "inv_002_happy_director_approval.pdf",
            po_no="PO-2026-1004",
            run_id="run_self_dir",
        )
        assert res["status"] == "waiting_approval" and res["approver_user_id"] == "emp_001"
        denied = wf.resume(director, res["approval_id"], "approved", "Tự duyệt")
        assert denied["error"]["code"] == "policy_denied"
        assert denied["error"]["reason"] == "self_approval_denied"
    finally:
        wf.close()


def test_centralized_branch_and_payroll_scope_helpers() -> None:
    """§3.4: Helper `branch_scope` và `scope='summary'` dùng chung đọc từ `config/policy.yaml`."""
    q1_staff = _ident("emp_012", "ops", "staff", "q1")
    hq_fin_mgr = _ident("emp_004", "finance", "manager", "hq")
    hr_mgr = _ident("emp_002", "hr", "manager", "hq")
    director = _ident("emp_001", "ops", "director", "hq")

    assert is_branch_scoped(q1_staff) is True
    assert is_branch_scoped(hq_fin_mgr) is False
    assert is_branch_scoped(director) is False

    assert resolve_branch_scope(q1_staff, "q1")[0] is True
    assert resolve_branch_scope(q1_staff, "q3") == (False, None, "branch_scope_denied")
    assert resolve_branch_scope(director, "q3") == (True, "q3", "central_scope")

    assert check_payroll_scope(hq_fin_mgr, "summary").allowed is True
    assert check_payroll_scope(hq_fin_mgr, "all").allowed is False
    assert check_payroll_scope(hr_mgr, "all").allowed is True
    assert check_payroll_scope(q1_staff, "summary").allowed is False
