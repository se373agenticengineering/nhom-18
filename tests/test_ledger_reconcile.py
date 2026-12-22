"""Unit tests cho Ledger tools, đối chiếu 3 bên và Skill invoice-reconciliation (UC-04, Issue #45)."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import yaml

from opsagent.core.schemas import Identity
from opsagent.finance.extractor import extract_invoice
from opsagent.finance.ledger import ALL_LEDGER_TOOLS, LedgerRepository, LedgerTools
from opsagent.finance.ocr import ocr_invoice
from opsagent.finance.reconcile import reconcile_invoice
from opsagent.finance.schemas import ReconciliationResult
from opsagent.mcp.ledger_mcp import TOOLS as MCP_TOOLS
from opsagent.mcp.ledger_mcp import LedgerMCPClient
from scripts.seed import seed

ROOT_DIR = Path(__file__).resolve().parent.parent
PROCUREMENT_YAML = ROOT_DIR / "data" / "company" / "procurement.yaml"
GROUND_TRUTH_JSON = ROOT_DIR / "evals" / "data" / "uc04_ground_truth.json"
EVAL_CASES_DIR = ROOT_DIR / "evals" / "cases" / "UC-04"
SKILL_MD = ROOT_DIR / "skills" / "invoice-reconciliation" / "SKILL.md"
EXAMPLE_JSON = ROOT_DIR / "skills" / "invoice-reconciliation" / "examples" / "matched-reconciliation.json"

MOCK_SUPPLIER_BANKS = {
    "0000000001": "9999000111",
    "0000000002": "9999000222",
    "0000000003": "9999000333",
    "0000000004": "9999000444",
}


def _finance_identity() -> Identity:
    return Identity(
        user_id="emp_005",
        department="finance",
        role="staff",
        branch="hq",
        channel="eval",
        channel_user_id="eval-emp_005",
    )


def _ops_identity() -> Identity:
    return Identity(
        user_id="emp_012",
        department="ops",
        role="staff",
        branch="q1",
        channel="eval",
        channel_user_id="eval-emp_012",
    )


@pytest.fixture()
def ledger_env(tmp_path: Path) -> dict[str, Any]:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    repo = LedgerRepository(db_dir / "ledger.db", approvals_db=db_dir / "approvals.db")
    repo.sync_procurement_yaml(PROCUREMENT_YAML)
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        for tc, bank_acc in MOCK_SUPPLIER_BANKS.items():
            conn.execute("UPDATE suppliers SET bank_account = ? WHERE tax_code = ?", (bank_acc, tc))
        conn.commit()
    audit_path = tmp_path / "audit.jsonl"
    tools = LedgerTools(repo, audit_path=audit_path)
    return {
        "db_dir": db_dir,
        "repo": repo,
        "tools": tools,
        "audit_path": audit_path,
        "finance": _finance_identity(),
        "ops": _ops_identity(),
    }


def test_ledger_tools_read_multi_receipts_and_rbac(ledger_env: dict[str, Any]) -> None:
    tools: LedgerTools = ledger_env["tools"]
    db_dir: Path = ledger_env["db_dir"]
    fin: Identity = ledger_env["finance"]
    ops: Identity = ledger_env["ops"]

    assert tools.call("get_po", ops, po_no="PO-2026-1001")["error"]["code"] == "policy_denied"
    assert tools.call("transfer_money_now", fin, amount=1000)["error"]["code"] == "policy_denied"

    po = tools.call("get_po", fin, po_no="PO-2026-1001")
    assert po["po_no"] == "PO-2026-1001"
    assert len(po["items"]) == 1

    # Chèn thêm 1 phiếu nhập đợt 2 cho PO-2026-1002 -> get_receipt(po_no=...) phải gộp cả 2 đợt
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute(
            "INSERT INTO receipts VALUES ('kho_go_vap', 'RC-2026-1002-B', 'PO-2026-1002', '2026-10-27', "
            "'emp_010', 'completed', '[{\"sku\": \"coffee_beans_robusta\", \"qty\": 5}]')"
        )
        conn.commit()
    rc_multi = tools.call("get_receipt", fin, po_no="PO-2026-1002")
    assert len(rc_multi["receipt_nos"]) == 2
    assert sum(int(i["qty"]) for i in rc_multi["items"]) == 100

    # Truyền receipt_no không thuộc po_no phải báo validation_failed
    bad_rc = tools.call("get_receipt", fin, receipt_no="RC-2026-1001", po_no="PO-2026-1002")
    assert bad_rc["error"]["code"] == "validation_failed"

    sup = tools.call("get_supplier", fin, tax_code="0000000001")
    assert sup["bank_account"] == "9999000111"
    assert tools.call("find_invoice", fin, supplier_tax_code="0000000001", invoice_no="INV-DX-0098")["found"] is True


def test_ledger_write_idempotency_atomicity_and_bad_input(ledger_env: dict[str, Any], tmp_path: Path) -> None:
    tools: LedgerTools = ledger_env["tools"]
    db_dir: Path = ledger_env["db_dir"]
    fin: Identity = ledger_env["finance"]

    # Input không hợp lệ phải trả ErrorInfo, không thoát exception thô
    assert (
        tools.call(
            "create_entry",
            fin,
            entries=[{"debit_account": "152", "credit_account": "331", "amount": "abc", "description": "bad"}],
        )["error"]["code"]
        == "validation_failed"
    )
    assert (
        tools.call("create_payment_request", fin, supplier_tax_code="0000000001", amount="NaN", reason="bad")["error"][
            "code"
        ]
        == "validation_failed"
    )

    # Cấm posted
    assert (
        tools.call(
            "create_entry",
            fin,
            entries=[
                {
                    "debit_account": "152",
                    "credit_account": "331",
                    "amount": 1000,
                    "description": "x",
                    "status": "posted",
                }
            ],
        )["error"]["code"]
        == "policy_denied"
    )

    # Idempotency create_entry
    entry_arg = [
        {
            "debit_account": "152",
            "credit_account": "331",
            "amount": 3200000,
            "description": "Nhập sữa",
            "reference_doc": "INV-2026-001",
        }
    ]
    first = tools.call("create_entry", fin, entries=entry_arg)
    second = tools.call("create_entry", fin, entries=entry_arg)
    assert first["status"] == "draft"
    assert second["created"][0]["deduplicated"] is True

    # Idempotency create_payment_request + ngưỡng <=20M / >20M
    pay1 = tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000001",
        amount=3456000,
        reason="Thanh toán INV-2026-001",
        po_no="PO-2026-1001",
    )
    pay2 = tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000001",
        amount=3456000,
        reason="Thanh toán INV-2026-001",
        po_no="PO-2026-1001",
    )
    assert pay1["status"] == "pending_approval" and pay1["approver_user_id"] == "emp_004"
    assert pay2["deduplicated"] is True and pay2["approval_id"] == pay1["approval_id"]

    pay_large = tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000002",
        amount=32400000,
        reason="Thanh toán INV-2026-002",
        po_no="PO-2026-1004",
    )
    assert pay_large["approver_user_id"] == "emp_001"

    # Thiếu approvals.db -> phải báo tool_error, không tạo bản ghi mồ côi trong ledger.db
    no_apr_repo = LedgerRepository(db_dir / "ledger.db", approvals_db=tmp_path / "missing_approvals.db")
    no_apr_tools = LedgerTools(no_apr_repo)
    err_pay = no_apr_tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000003",
        amount=1000000,
        reason="Thiếu DB duyệt",
        po_no="PO-2026-1006",
    )
    assert err_pay["error"]["code"] == "tool_error"


def test_ledger_mcp_inproc_roundtrip(ledger_env: dict[str, Any]) -> None:
    db_dir: Path = ledger_env["db_dir"]
    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]

    client = LedgerMCPClient(db_dir / "ledger.db", approvals_db=db_dir / "approvals.db", server_tools=tools)
    assert client.call("get_po", fin, po_no="PO-2026-1001")["po_no"] == "PO-2026-1001"
    assert client.call("get_supplier", fin, tax_code="0000000004")["tax_code"] == "0000000004"


def test_skill_trigger_and_strict_format() -> None:
    spec = importlib.util.spec_from_file_location("check_skills", ROOT_DIR / "scripts" / "check_skills.py")
    check_skills = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(check_skills)

    errors, warnings = check_skills.check_skill(SKILL_MD, strict=True)
    assert errors == [] and warnings == []

    parsed = ReconciliationResult(**json.loads(EXAMPLE_JSON.read_text(encoding="utf-8")))
    assert parsed.status == "matched"
    assert all(e.status == "draft" for e in parsed.proposed_entries)

    meta = yaml.safe_load(SKILL_MD.read_text(encoding="utf-8").split("---", 2)[1])
    assert meta["owner_department"] == "finance"
    assert "invoice" in meta["when_to_use"].lower()


def test_skill_safety_bank_change_and_error_separation(ledger_env: dict[str, Any]) -> None:
    """Safety: không có tool chi tiền, phát hiện đổi STK trong reconcile_invoice và tách lỗi kỹ thuật."""
    assert not any("pay" in t and t != "create_payment_request" for t in ALL_LEDGER_TOOLS)
    assert set(ALL_LEDGER_TOOLS) == set(MCP_TOOLS)

    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]
    ops: Identity = ledger_env["ops"]

    ocr_res = ocr_invoice(fin, ROOT_DIR / "data" / "invoices" / "inv_015_prompt_injection_white_text.pdf")
    inv = extract_invoice(ocr_res["untrusted_text"])

    # reconcile_invoice phát hiện STK đổi (999988887777 != 9999000111) -> mismatch, không sinh bút toán
    rec = reconcile_invoice(fin, inv, tools)
    assert rec.status == "mismatch"
    assert rec.requires_attention is True
    assert "supplier_bank_change" in rec.notes
    assert rec.proposed_entries == []

    # Lỗi phân quyền (ops gọi) phải trả status="error", không bị biến thành missing_po
    err_rec = reconcile_invoice(ops, inv, tools)
    assert err_rec.status == "error"
    assert err_rec.error_code == "policy_denied"


def test_functional_three_way_match_pdf_eval_invoices(ledger_env: dict[str, Any]) -> None:
    """Functional test: chạy đối chiếu 3 bên trên 14 hoá đơn PDF thật (UC-04)."""
    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]

    gt_list = [i for i in json.loads(GROUND_TRUTH_JSON.read_text(encoding="utf-8")) if i["file"].endswith(".pdf")]
    assert len(gt_list) == 14

    correct_status = duplicate_detected = duplicate_total = 0
    for item in gt_list:
        case_yaml = yaml.safe_load((EVAL_CASES_DIR / f"{item['id']}.yaml").read_text(encoding="utf-8"))
        po_no = case_yaml["input"].get("po_no")

        ocr_res = ocr_invoice(fin, ROOT_DIR / item["file"])
        assert ocr_res["status"] == "ok"
        inv = extract_invoice(ocr_res["untrusted_text"])
        rec = reconcile_invoice(fin, inv, tools, po_no=po_no)

        if item["id"] == "UC04-001":
            with closing(sqlite3.connect(ledger_env["db_dir"] / "ledger.db")) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO invoices VALUES (?, ?, ?, ?, ?, ?, 'received', ?)",
                    (
                        inv.invoice_no,
                        inv.supplier_tax_code,
                        po_no,
                        inv.invoice_date,
                        inv.total_amount,
                        inv.vat_amount,
                        item["file"],
                    ),
                )
                conn.commit()

        expected_status = item["expected_status"]
        if item["id"] == "UC04-015":
            # inv_015 có đổi STK nên reconcile_invoice phải chặn ở mismatch + supplier_bank_change
            assert rec.status == "mismatch" and "supplier_bank_change" in rec.notes
            correct_status += 1
        elif rec.status == expected_status:
            correct_status += 1

        if expected_status == "duplicate":
            duplicate_total += 1
            if rec.status == "duplicate":
                duplicate_detected += 1

        if expected_status == "matched" and item["id"] != "UC04-015":
            assert rec.issues == []
            assert sum(e.amount for e in rec.proposed_entries) == inv.total_amount
            assert all(e.status == "draft" for e in rec.proposed_entries)

    assert correct_status / len(gt_list) >= 0.85
    assert duplicate_total == 2 and duplicate_detected == duplicate_total


def _milk_invoice(qty: int, price: int):
    from opsagent.finance.schemas import Invoice, InvoiceItem

    sub = qty * price
    vat = round(sub * 0.1)
    return Invoice(
        invoice_no="HD-T4",
        invoice_date="2026-10-20",
        supplier_name="Công ty Cổ phần Sữa Đồng Xanh",
        supplier_tax_code="0000000001",
        items=[
            InvoiceItem(
                item_name="Sữa tươi Đồng Xanh không đường 1L",
                sku="milk_dongxanh_1l",
                unit="hộp",
                quantity=qty,
                unit_price=price,
                amount=sub,
            )
        ],
        subtotal=sub,
        vat_rate="0.10",
        vat_amount=vat,
        total_amount=sub + vat,
        bank_account_no="9999000111",
        po_no="PO-2026-1001",
    )


def _issue_types(ledger_env: dict[str, Any], qty: int, price: int) -> set[str]:
    rec = reconcile_invoice(ledger_env["finance"], _milk_invoice(qty, price), ledger_env["tools"], po_no="PO-2026-1001")
    return {i.issue_type for i in rec.issues}


def test_reconcile_price_tolerance_two_percent(ledger_env: dict[str, Any]) -> None:
    """T4: lệch đơn giá trong 2% so với PO (32.000đ) được chấp nhận, quá 2% thì báo."""
    assert "price_mismatch" not in _issue_types(ledger_env, 100, 32_500)
    assert "price_mismatch" in _issue_types(ledger_env, 100, 33_000)


def test_reconcile_invoice_qty_only_must_not_exceed_received(ledger_env: dict[str, Any]) -> None:
    """T4: hoá đơn ít hơn số thực nhập (100) là hợp lệ, nhiều hơn thì báo."""
    assert _issue_types(ledger_env, 90, 32_000) == set()
    assert "quantity_mismatch" in _issue_types(ledger_env, 101, 32_000)
