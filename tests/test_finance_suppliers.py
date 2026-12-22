"""Kế toán hiểu tên nhà cung cấp người dùng gõ, không chỉ mã số thuế."""

import pytest

from opsagent.api.demo_agent import _default_finance_handler
from opsagent.core.schemas import Identity, Subtask
from opsagent.finance.suppliers import find_suppliers, resolve_supplier_id
from scripts.seed import seed


@pytest.fixture
def db(tmp_path):
    seed(output=tmp_path / "var")
    return tmp_path / "var"


def ask(db, action, who=("emp_005", "finance", "staff", "hq"), **inputs):
    user_id, department, role, branch = who
    ident = Identity(
        user_id=user_id, department=department, role=role, branch=branch, channel="web", channel_user_id=user_id
    )
    handler = _default_finance_handler(db, audit_path=db.parent / "audit.jsonl")
    return handler(Subtask(id="t1", department="finance", action=action, inputs=inputs), ident)


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("0000000001", "0000000001"),
        ("Sữa Đồng Xanh", "0000000001"),
        ("cong ty sua dong xanh", "0000000001"),
        ("Mộc Miên", "0000000002"),
        ("Bao bì Sinh thái Xanh", "0000000004"),
        ("Sữa", "Sữa"),  # hai nhà cung cấp: không tự chọn
        ("Công ty", "Công ty"),
        ("Không Có Thật", "Không Có Thật"),
        ("", ""),
    ],
)
def test_resolve_supplier(db, raw, code):
    assert resolve_supplier_id(db, raw) == code


def test_supplier_and_invoice_lookup_by_name(db):
    info = ask(db, "get_supplier_info", supplier_id="Sữa Đồng Xanh")
    assert info.status == "done" and "0000000001" in info.summary
    invoice = ask(db, "lookup_invoice", supplier_id="Sữa Đồng Xanh", invoice_no="INV-DX-0098")
    assert invoice.output["found"] is True


def test_unknown_or_ambiguous_supplier_is_asked_back_not_reported_as_no_data(db):
    assert len(find_suppliers(db, "Sữa")) == 2
    for action, extra in (
        ("get_supplier_info", {}),
        ("lookup_invoice", {"invoice_no": "INV-DX-0098"}),
        ("list_payables_due", {"date_to": "2026-10-31"}),
    ):
        two = ask(db, action, supplier_id="Sữa", **extra)
        assert two.status == "failed" and "Đồng Xanh" in two.summary and "Thanh Bình" in two.summary
        none = ask(db, action, supplier_id="Không Có Thật", **extra)
        assert none.status == "failed" and "Không tìm thấy nhà cung cấp" in none.summary


def test_payables_follow_supplier_and_period(db, monkeypatch):
    monkeypatch.setenv("OPSAGENT_TODAY", "2026-10-28")
    one = ask(db, "list_payables_due", supplier_id="Sữa Đồng Xanh", date_to="2026-10-31")
    assert one.output["total_amount"] == 3_200_000 and "3.200.000đ" in one.summary
    assert [i["invoice_no"] for i in one.output["invoices"]] == ["INV-DX-0098"]
    assert ask(db, "list_payables_due").output["invoices"] == []
    assert len(ask(db, "list_payables_due", date_to="2026-11-30").output["invoices"]) == 2


def test_supplier_names_are_not_shown_without_ledger_permission(db):
    staff = ("emp_012", "ops", "staff", "q1")
    for action in ("get_supplier_info", "lookup_invoice", "list_payables_due"):
        res = ask(db, action, who=staff, supplier_id="Sữa", invoice_no="INV-DX-0098")
        assert res.status == "failed" and res.error.code == "policy_denied"
        assert "Đồng Xanh" not in res.summary
