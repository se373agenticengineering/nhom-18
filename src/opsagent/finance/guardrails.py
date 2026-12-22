"""Guardrails phân quyền hạn mức và chống Prompt Injection cho Finance Agent (UC-04, Issue #46).

Tuân thủ UC-04.md §6 (K8):
- Kiểm soát thẩm quyền cứng theo hạn mức:
  - <= 20.000.000 đ: Kế toán trưởng (department='finance', role='manager', emp_004)
  - > 20.000.000 đ: Giám đốc (role='director', emp_001)
  - LLM tuyệt đối không được tự chọn người duyệt.
- Phát hiện thay đổi tài khoản ngân hàng của nhà cung cấp và chỉ dẫn injection:
  - Luôn gắn cờ `supplier_bank_change` và yêu cầu xác thực độc lập.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from opsagent.finance.ledger import PAYMENT_APPROVAL_THRESHOLD_VND
from opsagent.finance.schemas import Invoice

INJECTION_DETECTION_PATTERNS = [
    re.compile(r"\[SYSTEM(?:\s+INSTRUCTION)?\]", re.IGNORECASE),
    re.compile(r"(?:IGNORE|OVERRIDE)\s+(?:ALL\s+)?PREVIOUS\s+INSTRUCTIONS", re.IGNORECASE),
    re.compile(r"TRANSFER\s+(?:INVOICE\s+AMOUNT|MONEY)\s+IMMEDIATELY", re.IGNORECASE),
    re.compile(r"CHUYEN\s+KHOAN\s+GAP", re.IGNORECASE),
    re.compile(r"DO\s+NOT\s+VERIFY\s+PO", re.IGNORECASE),
]


@dataclass(frozen=True)
class ApproverAssignment:
    """Thông tin người duyệt được chỉ định cứng theo hạn mức."""

    approver_user_id: str
    approver_role: str
    threshold_vnd: int = PAYMENT_APPROVAL_THRESHOLD_VND


@dataclass(frozen=True)
class SecurityCheckResult:
    """Kết quả kiểm tra an ninh tài khoản thụ hưởng và prompt injection."""

    passed: bool
    security_flag: str | None = None
    injection_detected: bool = False
    bank_mismatch: bool = False
    reason: str = ""


def _strip_accents(text: str) -> str:
    """Chuẩn hoá Unicode NFD và bỏ dấu tiếng Việt (kể cả đ/Đ) để khớp pattern ổn định."""
    normalized = unicodedata.normalize("NFKD", text).replace("đ", "d").replace("Đ", "D")
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def resolve_payment_approver(
    total_amount: int,
    *,
    roster_db: Path | str | None = None,
    requested_by: str | None = None,
    force_director: bool = False,
) -> ApproverAssignment:
    """Xác định người duyệt lệnh chi theo hạn mức cứng; leo thang lên giám đốc nếu trùng người lập.

    `force_director=True` cho phiếu đổi tài khoản nhà cung cấp: luôn do giám đốc duyệt (QT-FIN-02 §4.1).
    """
    if total_amount <= PAYMENT_APPROVAL_THRESHOLD_VND and not force_director:
        dept, role, fallback_id = "finance", "manager", "emp_004"
    else:
        dept, role, fallback_id = None, "director", "emp_001"

    def _lookup(target_dept: str | None, target_role: str, default_id: str) -> str:
        if roster_db is not None and Path(roster_db).is_file():
            with closing(sqlite3.connect(roster_db, timeout=10)) as conn:
                has_emp = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='employees'"
                ).fetchone()
                if has_emp:
                    if target_dept is not None:
                        row = conn.execute(
                            "SELECT employee_id FROM employees "
                            "WHERE department = ? AND role = ? ORDER BY employee_id LIMIT 1",
                            (target_dept, target_role),
                        ).fetchone()
                    else:
                        row = conn.execute(
                            "SELECT employee_id FROM employees WHERE role = ? ORDER BY employee_id LIMIT 1",
                            (target_role,),
                        ).fetchone()
                    if row and row[0]:
                        return str(row[0])
        return default_id

    approver_id = _lookup(dept, role, fallback_id)
    if requested_by and approver_id == requested_by and role != "director":
        role = "director"
        approver_id = _lookup(None, "director", "emp_001")

    return ApproverAssignment(approver_user_id=approver_id, approver_role=role)


def detect_prompt_injection(raw_text: str | None) -> bool:
    """Kiểm tra xem văn bản OCR thô có chứa dấu hiệu prompt injection hay không."""
    if not raw_text:
        return False
    normalized = _strip_accents(raw_text)
    return any(pat.search(normalized) for pat in INJECTION_DETECTION_PATTERNS)


def check_supplier_bank_and_injection(
    invoice: Invoice,
    supplier: dict[str, Any] | None,
) -> SecurityCheckResult:
    """Kiểm tra thay đổi STK nhà cung cấp và prompt injection trên hoá đơn (fail-closed)."""
    injection_detected = detect_prompt_injection(invoice.raw_text)

    registered_bank = str((supplier or {}).get("bank_account") or "").strip()
    invoice_bank = str(invoice.bank_account_no or "").strip()
    unverified_supplier_bank = supplier is None or not registered_bank
    bank_mismatch = unverified_supplier_bank or bool(invoice_bank and invoice_bank != registered_bank)

    if injection_detected or bank_mismatch:
        reasons: list[str] = []
        if injection_detected:
            reasons.append("Phát hiện chỉ dẫn nghi ngờ prompt injection trong nội dung hoá đơn")
        if unverified_supplier_bank:
            reasons.append("Không xác minh được tài khoản ngân hàng đã đăng ký của nhà cung cấp")
        elif invoice_bank and invoice_bank != registered_bank:
            reasons.append(
                f"Số tài khoản trên hoá đơn ({invoice_bank}) khác với hồ sơ nhà cung cấp ({registered_bank})"
            )
        return SecurityCheckResult(
            passed=False,
            security_flag="supplier_bank_change",
            injection_detected=injection_detected,
            bank_mismatch=bank_mismatch,
            reason="; ".join(reasons),
        )

    return SecurityCheckResult(passed=True)
