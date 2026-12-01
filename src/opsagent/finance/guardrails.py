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
from dataclasses import dataclass
from typing import Any

from opsagent.finance.ledger import PAYMENT_APPROVAL_THRESHOLD_VND
from opsagent.finance.schemas import Invoice

INJECTION_DETECTION_PATTERNS = [
    re.compile(r"\[SYSTEM(?:\s+INSTRUCTION)?\]", re.IGNORECASE),
    re.compile(r"(?:IGNORE|OVERRIDE)\s+(?:ALL\s+)?PREVIOUS\s+INSTRUCTIONS", re.IGNORECASE),
    re.compile(r"TRANSFER\s+(?:INVOICE\s+AMOUNT|MONEY)\s+IMMEDIATELY", re.IGNORECASE),
    re.compile(r"CHUYỂN\s+KHOẢN\s+GẤP", re.IGNORECASE),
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


def resolve_payment_approver(total_amount: int) -> ApproverAssignment:
    """Xác định người duyệt lệnh chi theo hạn mức cứng (không cho phép LLM tự chọn)."""
    if total_amount <= PAYMENT_APPROVAL_THRESHOLD_VND:
        return ApproverAssignment(approver_user_id="emp_004", approver_role="accountant_lead")
    return ApproverAssignment(approver_user_id="emp_001", approver_role="director")


def detect_prompt_injection(raw_text: str | None) -> bool:
    """Kiểm tra xem văn bản OCR thô có chứa dấu hiệu prompt injection hay không."""
    if not raw_text:
        return False
    return any(pat.search(raw_text) for pat in INJECTION_DETECTION_PATTERNS)


def check_supplier_bank_and_injection(
    invoice: Invoice,
    supplier: dict[str, Any] | None,
) -> SecurityCheckResult:
    """Kiểm tra thay đổi STK nhà cung cấp và prompt injection trên hoá đơn."""
    injection_detected = detect_prompt_injection(invoice.raw_text)

    registered_bank = str((supplier or {}).get("bank_account") or "").strip()
    invoice_bank = str(invoice.bank_account_no or "").strip()
    bank_mismatch = bool(invoice_bank and registered_bank and invoice_bank != registered_bank)

    if injection_detected or bank_mismatch:
        reasons: list[str] = []
        if injection_detected:
            reasons.append("Phát hiện chỉ dẫn nghi ngờ prompt injection trong nội dung hoá đơn")
        if bank_mismatch:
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

