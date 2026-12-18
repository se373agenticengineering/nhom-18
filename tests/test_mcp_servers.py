"""Unit tests cho `ledger_mcp`, `inventory_mcp`, và `crm_mcp` (Issue #93, contracts §6)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from opsagent.core.trace import Tracer
from opsagent.mcp import CrmMCPClient, InventoryMCPClient, LedgerMCPClient
from scripts.seed import seed

FINANCE_STAFF = {
    "user_id": "emp_005",
    "department": "finance",
    "role": "staff",
    "branch": "hq",
    "channel": "eval",
    "channel_user_id": "eval-emp_005",
}

OPS_Q1 = {
    "user_id": "emp_011",
    "department": "ops",
    "role": "manager",
    "branch": "q1",
    "channel": "eval",
    "channel_user_id": "eval-emp_011",
}

OPS_KHO = {
    "user_id": "emp_010",
    "department": "ops",
    "role": "staff",
    "branch": "kho_go_vap",
    "channel": "eval",
    "channel_user_id": "eval-emp_010",
}

SALES_HQ = {
    "user_id": "emp_008",
    "department": "sales",
    "role": "staff",
    "branch": "hq",
    "channel": "eval",
    "channel_user_id": "eval-emp_008",
}

DIRECTOR = {
    "user_id": "emp_001",
    "department": "ops",
    "role": "director",
    "branch": "hq",
    "channel": "eval",
    "channel_user_id": "eval-emp_001",
}


def _seed_env(tmp_path: Path) -> Path:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    return db_dir


@pytest.mark.parametrize("transport", ["inproc", "stdio"])
def test_ledger_mcp_tools_and_safety(tmp_path: Path, transport: str) -> None:
    db_dir = _seed_env(tmp_path)
    trace = Tracer("run_ledger_mcp", root=tmp_path / "traces")
    audit_path = tmp_path / "audit.jsonl"
    client = LedgerMCPClient(db_dir, trace=trace, transport=transport, audit_path=audit_path)
    try:
        assert set(client.client.list_tools()) == {
            "get_po",
            "get_receipt",
            "find_invoice",
            "get_supplier",
            "create_entry",
            "create_payment_request",
        }
        po = client.call("get_po", FINANCE_STAFF, run_id="run_ledger_mcp", po_no="PO-2026-1001")
        assert po["po_no"] == "PO-2026-1001"
        assert len(po["items"]) == 1

        rc = client.call("get_receipt", FINANCE_STAFF, run_id="run_ledger_mcp", po_no="PO-2026-1001")
        assert rc["receipt_no"] == "RC-2026-1001"

        dup = client.call(
            "find_invoice",
            FINANCE_STAFF,
            run_id="run_ledger_mcp",
            supplier_tax_code="0000000001",
            invoice_no="INV-DX-0098",
        )
        assert dup["found"] is True

        sup = client.call("get_supplier", FINANCE_STAFF, run_id="run_ledger_mcp", tax_code="0000000001")
        assert sup["tax_code"] == "0000000001"

        # Non-finance bị chặn
        denied = client.call("get_po", OPS_Q1, run_id="run_ledger_mcp", po_no="PO-2026-1001")
        assert denied["error"]["code"] == "policy_denied"

        # create_entry chỉ cho draft
        bad_entry = client.call(
            "create_entry",
            FINANCE_STAFF,
            run_id="run_ledger_mcp",
            entries=[
                {
                    "debit_account": "152",
                    "credit_account": "331",
                    "amount": 1000,
                    "description": "x",
                    "status": "posted",
                }
            ],
        )
        assert bad_entry["error"]["code"] == "policy_denied"

        ok_entry = client.call(
            "create_entry",
            FINANCE_STAFF,
            run_id="run_ledger_mcp",
            entries=[{"debit_account": "152", "credit_account": "331", "amount": 3200000, "description": "Sữa"}],
        )
        assert ok_entry["status"] == "draft"

        pay = client.call(
            "create_payment_request",
            FINANCE_STAFF,
            run_id="run_ledger_mcp",
            supplier_tax_code="0000000001",
            amount=3456000,
            reason="Thanh toán PO-2026-1001",
            po_no="PO-2026-1001",
        )
        assert pay["status"] == "pending_approval"
        assert pay["approver_user_id"] == "emp_004"
    finally:
        client.close()

    if transport == "inproc":
        lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
        assert any(entry["decision"] == "deny" and entry["reason"] == "policy_denied" for entry in lines)


@pytest.mark.parametrize("transport", ["inproc", "stdio"])
def test_inventory_mcp_tools_and_branch_scope(tmp_path: Path, transport: str) -> None:
    db_dir = _seed_env(tmp_path)
    trace = Tracer("run_inv_mcp", root=tmp_path / "traces")
    client = InventoryMCPClient(db_dir, trace=trace, transport=transport)
    try:
        assert set(client.client.list_tools()) == {
            "get_stock",
            "list_below_min",
            "list_stock",
            "list_stock_transfers",
            "create_stock_request",
        }

        # Quản lý chi nhánh Q1 chỉ xem được chi nhánh q1
        stock_q1 = client.call("get_stock", OPS_Q1, run_id="run_inv_mcp", sku="milk_dongxanh_1l")
        assert [s["branch"] for s in stock_q1["stocks"]] == ["q1"]

        # Truy cập chi nhánh khác bị chặn
        denied_branch = client.call("get_stock", OPS_Q1, run_id="run_inv_mcp", sku="milk_dongxanh_1l", branch="q3")
        assert denied_branch["error"]["code"] == "policy_denied"

        # Nhân viên kho trung tâm xem được toàn bộ chi nhánh
        stock_all = client.call("get_stock", OPS_KHO, run_id="run_inv_mcp", sku="milk_dongxanh_1l")
        assert len(stock_all["stocks"]) == 6

        below = client.call("list_below_min", OPS_KHO, run_id="run_inv_mcp")
        assert isinstance(below["items"], list)

        # list_stock: quản lý Q1 chỉ thấy tồn kho quán mình, có tên mặt hàng; chi nhánh khác bị chặn
        full_q1 = client.call("list_stock", OPS_Q1, run_id="run_inv_mcp")
        assert full_q1["items"] and {i["branch"] for i in full_q1["items"]} == {"q1"}
        assert all(i["name"] for i in full_q1["items"])
        assert client.call("list_stock", OPS_Q1, run_id="run_inv_mcp", branch="q3")["error"]["code"] == "policy_denied"
        # bộ lọc: tên/SKU, nhóm hàng, chỉ dưới mức tối thiểu
        by_text = client.call("list_stock", OPS_Q1, run_id="run_inv_mcp", query="PAPER_CUP")
        assert by_text["items"] and all("paper_cup" in i["sku"] for i in by_text["items"])
        assert client.call("list_stock", OPS_Q1, run_id="run_inv_mcp", query="%")["items"] == []
        cat = full_q1["items"][0]["category"]
        assert {
            i["category"] for i in client.call("list_stock", OPS_Q1, run_id="run_inv_mcp", category=cat)["items"]
        } == {cat}
        low = client.call("list_stock", OPS_Q1, run_id="run_inv_mcp", below_min=True)["items"]
        assert all(i["quantity"] <= i["min_stock_level"] for i in low)

        req = client.call(
            "create_stock_request",
            OPS_Q1,
            run_id="run_inv_mcp",
            sku="milk_dongxanh_1l",
            branch="q1",
            quantity=50,
        )
        assert req["status"] == "pending_approval"
        assert req["branch"] == "q1"

        # Finance không được dùng inventory_mcp
        denied_dept = client.call("list_below_min", FINANCE_STAFF, run_id="run_inv_mcp")
        assert denied_dept["error"]["code"] == "policy_denied"

        # CS (UC-11) được đọc tồn kho qua get_stock để kiểm lô, nhưng không được ghi phiếu nhập hay list_below_min
        cs_manager = _ident("emp_008", "cs", "manager")
        cs_stock = client.call("get_stock", cs_manager, run_id="run_inv_mcp", sku="paper_cup_medium", branch="q1")
        assert cs_stock["sku"] == "paper_cup_medium"
        assert "error" not in cs_stock
        cs_denied_write = client.call(
            "create_stock_request",
            cs_manager,
            run_id="run_inv_mcp",
            sku="paper_cup_medium",
            branch="q1",
            quantity=10,
        )
        assert cs_denied_write["error"]["code"] == "policy_denied"
        cs_denied_below = client.call("list_below_min", cs_manager, run_id="run_inv_mcp")
        assert cs_denied_below["error"]["code"] == "policy_denied"
    finally:
        client.close()

    with closing(sqlite3.connect(db_dir / "inventory.db")) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM stock_requests WHERE status = 'pending_approval'").fetchone()[0]
    assert cnt == 1


@pytest.mark.parametrize("transport", ["inproc", "stdio"])
def test_crm_mcp_tools_and_rbac(tmp_path: Path, transport: str) -> None:
    db_dir = _seed_env(tmp_path)
    trace = Tracer("run_crm_mcp", root=tmp_path / "traces")
    client = CrmMCPClient(db_dir, trace=trace, transport=transport)
    try:
        assert set(client.client.list_tools()) == {
            "search_customer",
            "get_sales_summary",
            "get_customer",
            "create_customer",
            "update_deal",
        }

        cust = client.call("search_customer", SALES_HQ, run_id="run_crm_mcp", query="cus_")
        assert cust["count"] >= 1

        summary = client.call(
            "get_sales_summary",
            SALES_HQ,
            run_id="run_crm_mcp",
            date_from="2026-01-01",
            date_to="2026-12-31",
        )
        assert summary["order_count"] == 15
        assert summary["total_revenue"] == 46_200_000

        # Director cũng đọc được CRM
        dir_summary = client.call(
            "get_sales_summary",
            DIRECTOR,
            run_id="run_crm_mcp",
            date_from="2026-01-01",
            date_to="2026-12-31",
            branch="q1",
        )
        assert dir_summary["total_revenue"] == 10_500_000

        # Ops staff bị từ chối
        denied = client.call("search_customer", OPS_Q1, run_id="run_crm_mcp", query="cus_")
        assert denied["error"]["code"] == "policy_denied"
    finally:
        client.close()


def _ident(user_id: str, department: str, role: str) -> dict:
    return {
        "user_id": user_id,
        "department": department,
        "role": role,
        "branch": "hq",
        "channel": "eval",
        "channel_user_id": f"eval-{user_id}",
    }


# (danh tính, được đọc doanh thu, được tìm khách): tầng 1 (`policy.yaml`) và tầng 2 (`crm_mcp`) phải cùng kết luận
SALES_REPORT_MATRIX = {
    "admin": (_ident("emp_900", "ops", "admin"), False, True),
    "quan_ly_ngoai_sales": (_ident("emp_011", "ops", "manager"), False, False),
    "admin_phong_sales": (_ident("emp_901", "sales", "admin"), False, True),
    "nhan_vien_sales": (_ident("emp_008", "sales", "staff"), True, True),
    "quan_ly_sales": (_ident("emp_902", "sales", "manager"), True, True),
    "giam_doc": (_ident("emp_001", "ops", "director"), True, True),
}


@pytest.mark.parametrize("who", SALES_REPORT_MATRIX)
def test_sales_report_cung_ket_luan_o_hai_tang(tmp_path: Path, who: str) -> None:
    from opsagent.core.schemas import Identity
    from opsagent.policy.engine import PolicyEngine

    ident, may_read_report, may_search = SALES_REPORT_MATRIX[who]
    assert PolicyEngine().check(Identity(**ident), "sales.report", "read").allowed is may_read_report  # tầng 1

    crm = CrmMCPClient(_seed_env(tmp_path), transport="inproc")
    try:
        summary = crm.call("get_sales_summary", ident, date_from="2026-01-01", date_to="2026-12-31")  # tầng 2
        assert ("error" not in summary) is may_read_report
        if not may_read_report:
            assert summary["error"]["code"] == "policy_denied"
        search = crm.call("search_customer", ident, query="cus_")
        assert ("error" not in search) is may_search  # quyền tìm khách của admin được giữ nguyên
    finally:
        crm.close()


def test_mcp_idempotency_validation_and_atomic_approvals(tmp_path: Path) -> None:
    db_dir = _seed_env(tmp_path)
    audit_path = tmp_path / "audit.jsonl"
    ledger = LedgerMCPClient(db_dir, transport="inproc", audit_path=audit_path)
    inv = InventoryMCPClient(db_dir, transport="inproc", audit_path=audit_path)
    crm = CrmMCPClient(db_dir, transport="inproc", audit_path=audit_path)
    try:
        # Bad integer inputs trả validation_failed, không leak raw exception
        bad_pay = ledger.call(
            "create_payment_request",
            FINANCE_STAFF,
            supplier_tax_code="0000000001",
            amount="abc",
            reason="Test",
        )
        assert bad_pay["error"]["code"] == "validation_failed"

        bad_qty = inv.call("create_stock_request", OPS_Q1, sku="milk_dongxanh_1l", branch="q1", quantity=0)
        assert bad_qty["error"]["code"] == "validation_failed"

        bad_date = crm.call("get_sales_summary", SALES_HQ, date_from="2026-13-45", date_to="2026-12-31")
        assert bad_date["error"]["code"] == "validation_failed"

        # Idempotency cho create_payment_request & create_stock_request
        p1 = ledger.call(
            "create_payment_request",
            FINANCE_STAFF,
            supplier_tax_code="0000000001",
            amount=100000,
            reason="Test idemp",
            po_no="PO-2026-1001",
        )
        p2 = ledger.call(
            "create_payment_request",
            FINANCE_STAFF,
            supplier_tax_code="0000000001",
            amount=100000,
            reason="Test idemp",
            po_no="PO-2026-1001",
        )
        assert p1["request_id"] == p2["request_id"]
        assert p2["idempotent"] is True

        s1 = inv.call("create_stock_request", OPS_Q1, sku="milk_dongxanh_1l", branch="q1", quantity=10)
        s2 = inv.call("create_stock_request", OPS_Q1, sku="milk_dongxanh_1l", branch="q1", quantity=10)
        assert s1["request_id"] == s2["request_id"]
        assert s2["idempotent"] is True
        assert s1["approver_user_id"] == "emp_009"

        # create_entry idempotent theo reference_doc ngay cả khi không truyền entry_id
        e1 = ledger.call(
            "create_entry",
            FINANCE_STAFF,
            entries=[
                {
                    "debit_account": "152",
                    "credit_account": "331",
                    "amount": 500000,
                    "description": "Idempotent entry",
                    "reference_doc": "INV-IDEMP-01",
                }
            ],
        )
        e2 = ledger.call(
            "create_entry",
            FINANCE_STAFF,
            entries=[
                {
                    "debit_account": "152",
                    "credit_account": "331",
                    "amount": 500000,
                    "description": "Idempotent entry",
                    "reference_doc": "INV-IDEMP-01",
                }
            ],
        )
        assert e1["created"][0]["entry_id"] == e2["created"][0]["entry_id"]
        assert e2["created"][0]["idempotent"] is True

        # Admin ngoài phòng finance bị chặn ở ledger_mcp
        non_fin_admin = {**OPS_Q1, "role": "admin"}
        denied_adm = ledger.call("get_po", non_fin_admin, po_no="PO-2026-1001")
        assert denied_adm["error"]["code"] == "policy_denied"
    finally:
        ledger.close()
        inv.close()
        crm.close()

    # Mọi lỗi đều audit decision="deny"
    lines = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["decision"] == "deny" and e["reason"] == "validation_failed" for e in lines)


def test_ops_agent_split_title() -> None:
    from opsagent.assistant.departments.ops_agent import split_title

    assert split_title("Title: Kiểm tra tồn Q1\n\nCó 1 mặt hàng") == ("Kiểm tra tồn Q1", "Có 1 mặt hàng")
    assert split_title("**Title:** Xem tồn\nNội dung") == ("Xem tồn", "Nội dung")
    assert split_title("Không có tiêu đề") == (None, "Không có tiêu đề")
