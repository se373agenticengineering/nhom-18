"""Lớp action dùng chung: registry khớp agent.yaml/policy, quyền 2 tầng, phiếu chờ duyệt."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opsagent.actions import REGISTRY, ActionExecutor
from opsagent.actions.registry import MISSING
from opsagent.api.approvals import ApprovalService
from opsagent.core.schemas import Identity
from opsagent.graph.catalog import load_catalog
from opsagent.hr.workflow import HRWorkflow
from opsagent.mcp.crm_mcp import CrmTools
from opsagent.mcp.inventory_mcp import InventoryTools
from opsagent.mcp.ledger_mcp import LedgerTools
from opsagent.policy.engine import get_engine
from scripts.seed import seed


def _ident(uid: str, dept: str, role: str, branch: str) -> Identity:
    return Identity(user_id=uid, department=dept, role=role, branch=branch, channel="web", channel_user_id=f"web-{uid}")


OPS_MANAGER = _ident("emp_011", "ops", "manager", "q1")
OPS_STAFF = _ident("emp_010", "ops", "staff", "kho_go_vap")
SALES_STAFF = _ident("emp_008", "sales", "staff", "hq")
FINANCE_STAFF = _ident("emp_005", "finance", "staff", "hq")
HR_MANAGER = _ident("emp_002", "hr", "manager", "hq")


@pytest.fixture
def env(tmp_path: Path):
    db = tmp_path / "var"
    seed(output=db)
    audit = tmp_path / "audit.jsonl"
    ex = ActionExecutor(
        inventory=InventoryTools(db, audit_path=audit),
        ledger=LedgerTools(db, audit_path=audit),
        crm=CrmTools(db, audit_path=audit),
        approvals=ApprovalService(approvals_db=db / "approvals.db", audit_path=audit),
        audit_path=audit,
    )
    return ex, audit


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_registry_matches_agent_yaml_and_policy():
    declared = {f"{d}.{a}" for d, acts in load_catalog().items() for a in acts}
    assert set(REGISTRY) | MISSING == declared
    assert not set(REGISTRY) & MISSING
    policy_actions = get_engine().actions
    assert all(name in policy_actions for name in REGISTRY)


def test_create_stock_request_waits_for_approval(env):
    ex, audit = env
    res = ex.run(OPS_MANAGER, "ops.create_stock_request", {"sku": "paper_cup_medium", "qty": 100})
    assert res.status == "waiting_approval" and res.approval_id
    assert res.output["branch"] == "q1"  # mặc định chi nhánh của người gọi
    assert res.run_id.startswith("act_") and res.via == "manual"
    tiers = {(r.get("agent"), r["decision"]) for r in _rows(audit)}
    assert ("orchestrator", "allow") in tiers  # tầng 1 có ghi audit


def test_ops_manager_may_prepare_payment(env):
    ex, _ = env
    res = ex.run(
        OPS_MANAGER,
        "finance.prepare_payment",
        {"supplier_id": "0000000001", "amount": 3_000_000, "ref": "PO-2026-1001"},
    )
    assert res.status == "waiting_approval"
    assert res.output["approver_user_id"] != OPS_MANAGER.user_id


def test_ops_staff_denied_payment_with_audit(env):
    ex, audit = env
    res = ex.run(OPS_STAFF, "finance.prepare_payment", {"supplier_id": "0000000001", "amount": 1})
    assert res.status == "failed" and res.error.code == "policy_denied"
    assert res.summary == "Bạn không có quyền thực hiện việc này."
    assert _rows(audit)[-1]["decision"] == "deny"


def test_tier2_still_checks_when_tier1_allows(env):
    """sales.search_customer: sales được, ops bị chặn ngay tầng 1."""
    ex, _ = env
    assert ex.run(SALES_STAFF, "sales.search_customer", {"query": "a"}).status == "done"
    assert ex.run(OPS_STAFF, "sales.search_customer", {"query": "a"}).error.code == "policy_denied"


@pytest.mark.parametrize(
    ("inputs", "field"),
    [({"qty": 5}, "sku"), ({"sku": "paper_cup_medium"}, "qty")],
)
def test_missing_required_input(env, inputs, field):
    ex, audit = env
    res = ex.run(OPS_MANAGER, "ops.create_stock_request", inputs)
    assert res.error.code == "validation_failed" and res.field == field
    assert not audit.exists()  # chưa tới bước kiểm quyền


def test_identity_in_inputs_rejected(env):
    ex, _ = env
    res = ex.run(OPS_STAFF, "ops.list_below_min", {"identity": {"role": "director"}})
    assert res.status == "failed" and res.error.code == "validation_failed"


def test_unknown_and_missing_tool_actions(env):
    ex, _ = env
    assert ex.run(OPS_MANAGER, "ops.delete_everything", {}).error.code == "validation_failed"
    assert ex.run(OPS_MANAGER, "hr.get_payroll", {}).error.code == "validation_failed"


def test_leave_action_maps_required_form_reason_to_hr_message():
    class _HR:
        received = None

        def review(self, identity, message, submitted_at, *, run_id, request_approval, form):
            self.received = (identity, message, submitted_at, run_id, request_approval)
            self.form = form
            return {"status": "waiting_approval", "approval_id": "APR-LEAVE", "output": {}}

    hr = _HR()
    ex = ActionExecutor(hr=hr)
    result = ex.run(
        HR_MANAGER,
        "hr.review_leave",
        {
            "reason": "Kính đề nghị được nghỉ phép để đi khám bệnh.",
            "date_from": "2026-12-15",
            "date_to": "2026-12-15",
            "leave_type": "annual",
            "session": "full_day",
        },
    )

    assert result.status == "waiting_approval", result.error
    assert hr.received is not None
    assert hr.received[1].startswith("Kính đề nghị được nghỉ phép để đi khám bệnh.")
    assert "Ngày bắt đầu: 2026-12-15" in hr.received[1]
    assert "Ngày kết thúc: 2026-12-15" in hr.received[1]
    assert hr.form == {
        "date_from": "2026-12-15",
        "date_to": "2026-12-15",
        "leave_type": "annual",
        "session": "full_day",
    }


def test_leave_action_without_approval_is_not_reported_as_created():
    class _HR:
        def review(self, *_args, **_kwargs):
            return {
                "status": "done",
                "output": {"recommendation": "needs_info", "reasons": ["Chưa có lịch ca."]},
            }

    ex = ActionExecutor(hr=_HR())
    result = ex.run(
        HR_MANAGER,
        "hr.review_leave",
        {
            "reason": "Kính đề nghị được nghỉ phép để đi khám bệnh.",
            "date_from": "2026-10-29",
            "date_to": "2026-10-30",
            "leave_type": "annual",
            "session": "full_day",
        },
    )

    assert result.status == "failed"
    assert result.error.code == "validation_failed"
    assert "chưa gửi" in result.summary.casefold()
    assert result.approval_id is None


def test_service_not_configured(env):
    ex, _ = env
    res = ex.run(FINANCE_STAFF, "finance.reconcile_invoice", {"file": "x.pdf"})
    assert res.error.code == "tool_error"


def test_policy_error_fails_closed(env):
    class Broken:
        actions: dict = {}

        def check(self, *a, **k):
            raise RuntimeError("boom")

    ex, _ = env
    ex.policy_engine = Broken()
    assert ex.run(OPS_MANAGER, "ops.list_below_min", {}).error.code == "policy_denied"


def test_allowed_actions_follow_policy(env):
    ex, _ = env
    staff = set(ex.allowed_actions(OPS_STAFF))
    assert "ops.create_stock_request" not in staff and "finance.prepare_payment" not in staff
    assert "finance.prepare_payment" in ex.allowed_actions(OPS_MANAGER)


def test_assistant_and_manual_give_same_outcome(env):
    ex, _ = env
    manual = ex.run(OPS_MANAGER, "ops.list_below_min", {"branch": "q1"})
    bot = ex.run(OPS_MANAGER, "ops.list_below_min", {"branch": "q1"}, via="assistant")
    assert manual.status == bot.status == "done"
    assert manual.output == bot.output
    assert bot.run_id.startswith("run_") and bot.via == "assistant"


def test_ledger_tier2_matches_policy_for_ops(env):
    """Gọi thẳng tool (bỏ qua tầng 1): ops manager lập được đề nghị, ops staff và việc ghi sổ vẫn bị chặn."""
    ex, _ = env
    ledger = ex.services["ledger"]
    args = {"supplier_tax_code": "0000000001", "amount": 1_000_000, "reason": "test", "po_no": "PO-2026-1001"}
    assert ledger.call("create_payment_request", OPS_MANAGER, **args)["status"] == "pending_approval"
    assert ledger.call("create_payment_request", OPS_STAFF, **args)["error"]["code"] == "policy_denied"
    entry = [{"debit_account": "152", "credit_account": "331", "amount": 1, "description": "x"}]
    assert ledger.call("create_entry", OPS_MANAGER, entries=entry)["error"]["code"] == "policy_denied"


def test_ops_list_approvals_reads_only_own_queue_and_denies_admin(env):
    ex, _ = env
    # Tạo 1 phiếu nhập kho để kiểm hàng đợi có dữ liệu thật
    created = ex.run(OPS_MANAGER, "ops.create_stock_request", {"sku": "paper_cup_medium", "qty": 20})
    assert created.status == "waiting_approval" and created.approval_id

    mine = ex.run(OPS_MANAGER, "ops.list_approvals", {})
    assert mine.status == "done"
    assert any(it["approval_id"] == created.approval_id for it in mine.output["items"])

    admin = _ident("emp_099", "ops", "admin", "hq")
    denied = ex.run(admin, "ops.list_approvals", {})
    assert denied.status == "failed" and denied.error.code == "policy_denied"


def test_manual_action_audit_rows_carry_via(env):
    ex, audit_file = env
    ex.run(OPS_MANAGER, "ops.list_below_min", {}, via="manual")
    ex.run(OPS_MANAGER, "ops.list_below_min", {}, via="assistant")
    rows = _rows(audit_file)
    assert rows and all("via" in r for r in rows)  # cả tầng 1 lẫn tầng 2 (tool chạy ở luồng khác)
    assert {r["via"] for r in rows} == {"manual", "assistant"}


@pytest.mark.parametrize(("session", "leave_type"), [("full_day", "annual"), ("afternoon", "unpaid")])
def test_form_choice_wins_over_keywords_in_leave_reason(tmp_path: Path, session, leave_type):
    """Lý do có "buổi sáng"/"phép năm" không được đổi buổi và loại phép đã chọn trên form."""
    workflow = HRWorkflow(tmp_path / "hr", Path(__file__).resolve().parents[2] / "data" / "hr")
    result = ActionExecutor(hr=workflow).run(
        _ident("emp_012", "ops", "staff", "q1"),
        "hr.review_leave",
        {
            "reason": "Đưa con đi khám vào buổi sáng, đã hết phép năm của chồng.",
            "date_from": "2026-12-31",
            "date_to": "2026-12-31",
            "leave_type": leave_type,
            "session": session,
        },
    )

    assert result.approval_id, result.summary
    payload = workflow.repository.get_approval(result.approval_id)["payload"]
    assert (payload["session"], payload["leave_type"]) == (session, leave_type)


@pytest.mark.parametrize(
    ("field", "value"),
    [("session", "invalid"), ("leave_type", "sick"), ("date_from", "31/12/2026"), ("date_to", "2026-12-30")],
)
def test_invalid_leave_form_value_creates_no_ticket(tmp_path: Path, field, value):
    """Ô form sai phải báo đúng ô, không được suy lại từ chữ trong lý do rồi vẫn lập phiếu."""
    workflow = HRWorkflow(tmp_path / "hr", Path(__file__).resolve().parents[2] / "data" / "hr")
    form = {
        "reason": "Đi khám vào buổi sáng, dùng phép năm.",
        "date_from": "2026-12-31",
        "date_to": "2026-12-31",
        "leave_type": "annual",
        "session": "full_day",
    }
    result = ActionExecutor(hr=workflow).run(
        _ident("emp_012", "ops", "staff", "q1"), "hr.review_leave", {**form, field: value}
    )

    assert result.status == "failed" and result.error.code == "validation_failed", result.summary
    assert result.field == field and result.approval_id is None


def _pay(ledger, **over):
    args = {"supplier_tax_code": "0000000001", "amount": 1_000_000, "reason": "test", "po_no": "PO-2026-1001"}
    args.update(over)
    return ledger.call("create_payment_request", OPS_MANAGER, **args)


def test_payment_request_requires_matching_po(env):
    """C1: thiếu PO, PO không tồn tại, PO của NCC khác, PO chưa nhập kho đều bị từ chối."""
    ex, _ = env
    ledger = ex.services["ledger"]
    for over in (
        {"po_no": None},
        {"po_no": "PO-KHONG-CO"},
        {"po_no": "PO-2026-1002"},  # PO của nhà cung cấp khác
    ):
        assert _pay(ledger, **over)["error"]["code"] in {"validation_failed", "not_found"}, over
    assert _pay(ledger, supplier_tax_code="0000000003", po_no="PO-2026-1003")["error"]["code"] == "validation_failed"


def test_payment_requests_cannot_exceed_po_value(env):
    """C1: tổng các đề nghị trên một PO không vượt giá trị PO (kèm VAT)."""
    ex, _ = env
    ledger = ex.services["ledger"]
    assert _pay(ledger, amount=3_000_000)["status"] == "pending_approval"
    # PO 3,2 triệu, kèm VAT tối đa 3,52 triệu: thêm 500 nghìn vẫn được, thêm 100 nghìn nữa thì vượt
    assert _pay(ledger, amount=500_000)["status"] == "pending_approval"
    assert _pay(ledger, amount=100_000)["error"]["code"] == "validation_failed"
    assert _pay(ledger, amount=20_000_001)["error"]["code"] == "validation_failed"


def test_stock_transfers_summary_lists_items():
    """T13: tóm tắt chuyến hàng nêu mặt hàng, số lượng, nơi nhận, trạng thái."""
    from opsagent.actions.registry import _transfers_summary

    out = {
        "count": 1,
        "items": [
            {
                "item_name": "Siro vani",
                "sku": "syrup",
                "quantity": 20,
                "item_unit": "chai",
                "branch": "q1",
                "status": "ready",
            }
        ],
    }
    text = _transfers_summary(out)
    assert "Siro vani: 20 chai → q1 (sẵn sàng bàn giao)" in text
    assert _transfers_summary({"count": 0, "items": []}) == "Không có yêu cầu chuyển hàng nào."
