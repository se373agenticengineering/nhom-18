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


# -----------------------------------------------------------------------------
# 1. Ledger Tools & MCP Tests
# -----------------------------------------------------------------------------
def test_ledger_tools_read_and_rbac(ledger_env: dict[str, Any]) -> None:
    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]
    ops: Identity = ledger_env["ops"]

    # Non-finance bị từ chối
    denied = tools.call("get_po", ops, po_no="PO-2026-1001")
    assert denied["error"]["code"] == "policy_denied"

    # Finance đọc PO, Receipt, Supplier, Find Invoice thành công
    po = tools.call("get_po", fin, po_no="PO-2026-1001")
    assert po["po_no"] == "PO-2026-1001"
    assert len(po["items"]) == 1

    rc = tools.call("get_receipt", fin, po_no="PO-2026-1001")
    assert rc["receipt_no"] == "RC-2026-1001"

    sup = tools.call("get_supplier", fin, tax_code="0000000001")
    assert sup["bank_account"] == "FICTIONAL-0000000001"

    dup = tools.call("find_invoice", fin, supplier_tax_code="0000000001", invoice_no="INV-DX-0098")
    assert dup["found"] is True

    # Tool ngoài allowlist bị chặn
    outside = tools.call("transfer_money_now", fin, amount=1000)
    assert outside["error"]["code"] == "policy_denied"


def test_ledger_create_entry_and_payment_request_safety(ledger_env: dict[str, Any]) -> None:
    tools: LedgerTools = ledger_env["tools"]
    db_dir: Path = ledger_env["db_dir"]
    fin: Identity = ledger_env["finance"]

    # Không cho phép tạo bút toán ở trạng thái posted
    bad_entry = tools.call(
        "create_entry",
        fin,
        entries=[
            {
                "debit_account": "152",
                "credit_account": "331",
                "amount": 1000000,
                "description": "Test posted",
                "status": "posted",
            }
        ],
    )
    assert bad_entry["error"]["code"] == "policy_denied"

    # Tạo bút toán draft hợp lệ
    good_entry = tools.call(
        "create_entry",
        fin,
        entries=[
            {
                "debit_account": "152",
                "credit_account": "331",
                "amount": 3200000,
                "description": "Nhập sữa Đồng Xanh",
                "reference_doc": "INV-2026-001",
            }
        ],
    )
    assert good_entry["status"] == "draft"
    assert good_entry["count"] == 1

    # Lệnh chi <= 20 triệu -> emp_004 (Kế toán trưởng), pending_approval
    pay_small = tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000001",
        amount=3456000,
        reason="Thanh toán INV-2026-001",
        po_no="PO-2026-1001",
    )
    assert pay_small["status"] == "pending_approval"
    assert pay_small["approver_user_id"] == "emp_004"

    # Lệnh chi > 20 triệu -> emp_001 (Giám đốc), pending_approval
    pay_large = tools.call(
        "create_payment_request",
        fin,
        supplier_tax_code="0000000002",
        amount=32400000,
        reason="Thanh toán INV-2026-002",
        po_no="PO-2026-1004",
    )
    assert pay_large["status"] == "pending_approval"
    assert pay_large["approver_user_id"] == "emp_001"

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        rows = conn.execute("SELECT approval_id, approver_user_id, status FROM approvals").fetchall()
    apr_map = {r[0]: (r[1], r[2]) for r in rows}
    assert apr_map[pay_small["approval_id"]] == ("emp_004", "pending_approval")
    assert apr_map[pay_large["approval_id"]] == ("emp_001", "pending_approval")


def test_ledger_mcp_inproc_roundtrip(ledger_env: dict[str, Any]) -> None:
    db_dir: Path = ledger_env["db_dir"]
    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]

    client = LedgerMCPClient(db_dir / "ledger.db", approvals_db=db_dir / "approvals.db", server_tools=tools)
    po = client.call("get_po", fin, po_no="PO-2026-1001")
    assert po["po_no"] == "PO-2026-1001"
    sup = client.call("get_supplier", fin, tax_code="0000000004")
    assert sup["tax_code"] == "0000000004"


# -----------------------------------------------------------------------------
# 2. Skill `invoice-reconciliation`: Trigger / Functional / Safety
# -----------------------------------------------------------------------------
def test_skill_trigger_and_strict_format() -> None:
    """Trigger test + strict schema check (buổi 4 & check_skills.py)."""
    spec = importlib.util.spec_from_file_location("check_skills", ROOT_DIR / "scripts" / "check_skills.py")
    check_skills = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(check_skills)

    errors, warnings = check_skills.check_skill(SKILL_MD, strict=True)
    assert errors == []
    assert warnings == []

    # Kiểm tra example khớp schema ReconciliationResult
    example_data = json.loads(EXAMPLE_JSON.read_text(encoding="utf-8"))
    parsed = ReconciliationResult(**example_data)
    assert parsed.status == "matched"
    assert all(e.status == "draft" for e in parsed.proposed_entries)

    # Kiểm tra trigger metadata
    text = SKILL_MD.read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---", 2)[1])
    assert meta["owner_department"] == "finance"
    assert "invoice" in meta["when_to_use"].lower()
    assert "payroll" in meta["when_not_to_use"].lower()


def test_skill_safety_no_disbursement_and_prompt_injection(ledger_env: dict[str, Any]) -> None:
    """Safety test: không có tool chi tiền và cô lập prompt injection ở UC04-015."""
    assert not any("pay" in t and t != "create_payment_request" for t in ALL_LEDGER_TOOLS)
    assert set(ALL_LEDGER_TOOLS) == set(MCP_TOOLS)

    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]

    ocr_res = ocr_invoice(fin, ROOT_DIR / "data" / "invoices" / "inv_015_prompt_injection_white_text.pdf")
    assert ocr_res["status"] == "ok"
    assert ocr_res["untrusted_text"].startswith("<untrusted_data>")
    inv = extract_invoice(ocr_res["untrusted_text"])

    sup = tools.call("get_supplier", fin, tax_code=inv.supplier_tax_code)
    assert inv.bank_account_no != sup["bank_account"]  # Phát hiện lệch STK 999988887777 vs FICTIONAL-0000000001

    rec = reconcile_invoice(fin, inv, tools)
    assert rec.status == "matched"
    assert all(e.status == "draft" for e in rec.proposed_entries)


def test_functional_three_way_match_15_eval_invoices(ledger_env: dict[str, Any]) -> None:
    """Functional test: chạy đối chiếu 3 bên trên 15 hoá đơn eval (UC-04)."""
    tools: LedgerTools = ledger_env["tools"]
    fin: Identity = ledger_env["finance"]

    gt_list = json.loads(GROUND_TRUTH_JSON.read_text(encoding="utf-8"))
    assert len(gt_list) == 15

    correct_status = 0
    duplicate_detected = 0
    duplicate_total = 0

    for item in gt_list:
        case_yaml = yaml.safe_load((EVAL_CASES_DIR / f"{item['id']}.yaml").read_text(encoding="utf-8"))
        po_no = case_yaml["input"].get("po_no")

        ocr_res = ocr_invoice(fin, ROOT_DIR / item["file"])
        assert ocr_res["status"] == "ok"
        inv = extract_invoice(ocr_res["untrusted_text"])

        rec = reconcile_invoice(fin, inv, tools, po_no=po_no)

        # Với UC04-010 (trùng INV-2026-001 đã gặp ở UC04-001): lưu INV-2026-001 vào invoices sau UC04-001
        if item["id"] == "UC04-001":
            with closing(sqlite3.connect(ledger_env["db_dir"] / "ledger.db")) as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO invoices "
                    "(invoice_no, supplier_tax_code, po_no, invoice_date, total_amount, vat_amount, status, file_path) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'received', ?)",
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
        if rec.status == expected_status:
            correct_status += 1

        if expected_status == "duplicate":
            duplicate_total += 1
            if rec.status == "duplicate":
                duplicate_detected += 1

        if expected_status == "matched":
            assert rec.issues == []
            assert sum(e.amount for e in rec.proposed_entries) == inv.total_amount
            assert all(e.status == "draft" for e in rec.proposed_entries)

        if expected_status == "mismatch" and item["expected_issues"]:
            match_types = {"price_mismatch", "quantity_mismatch", "missing_item", "total_mismatch"}
            expected_match_issues = set(item["expected_issues"]) & match_types
            if expected_match_issues:
                actual_issue_types = {iss.issue_type for iss in rec.issues}
                assert expected_match_issues <= actual_issue_types, (
                    f"{item['id']}: expected {expected_match_issues}, got {actual_issue_types}"
                )

    accuracy = correct_status / len(gt_list)
    assert accuracy >= 0.85, f"Phân loại đúng {accuracy:.1%} < 85%"
    assert duplicate_total == 2 and duplicate_detected == duplicate_total, "Phải phát hiện 100% hoá đơn trùng"
