"""Pydantic schemas cho Finance Agent (UC-04) - Cà phê Gỗ Mộc.

Tuân thủ UC-04.md §4 và contracts.md §0:
- Tiền tệ: Đơn vị đồng (int), không dùng float cho tiền.
- Số lượng: Decimal (hỗ trợ số lẻ như kg, lít).
- Validator số học chặt chẽ: sai số tối đa 1 đồng.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field


class ArithmeticValidationError(ValueError):
    """Lỗi khi hoá đơn không thoả mãn ràng buộc số học."""

    def __init__(
        self,
        message: str,
        errors: list[str] | None = None,
        invoice: Any = None,
    ) -> None:
        super().__init__(message)
        self.errors = errors or []
        self.invoice = invoice


class InvoiceItem(BaseModel):
    """Một dòng chi tiết hàng hoá / dịch vụ trên hoá đơn."""

    item_name: str
    sku: str | None = None
    unit: str
    quantity: Decimal = Field(gt=0)
    unit_price: int = Field(ge=0)  # Đơn vị: đồng
    amount: int = Field(ge=0)  # Thành tiền: đồng


class Invoice(BaseModel):
    """Hoá đơn đầu vào đã được trích xuất và chuẩn hoá từ OCR."""

    invoice_no: str | None = None
    invoice_date: str | None = None  # Định dạng YYYY-MM-DD
    supplier_name: str | None = None
    supplier_tax_code: str | None = None
    buyer_name: str | None = None
    buyer_tax_code: str | None = None
    items: list[InvoiceItem] = Field(default_factory=list)
    subtotal: int = Field(ge=0)  # Tổng tiền hàng trước thuế: đồng
    vat_rate: Decimal = Field(ge=0)  # Thuế suất VAT (ví dụ: 0.08 hoặc 0.10)
    vat_amount: int = Field(ge=0)  # Tiền thuế VAT: đồng
    total_amount: int = Field(ge=0)  # Tổng cộng thanh toán: đồng
    bank_account_no: str | None = None
    bank_name: str | None = None
    po_no: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    raw_text: str | None = None  # Text gốc từ OCR để audit

    def is_arithmetic_valid(self) -> bool:
        """Kiểm tra nhanh tính hợp lệ số học."""
        return len(validate_invoice_arithmetic(self)) == 0

    def check_arithmetic(self) -> list[str]:
        """Trả về danh sách các lỗi sai lệch số học nếu có."""
        return validate_invoice_arithmetic(self)


class MatchIssue(BaseModel):
    """Sai lệch được phát hiện trong quá trình đối chiếu 3 bên."""

    issue_type: Literal["price_mismatch", "quantity_mismatch", "missing_item", "total_mismatch"]
    item_name: str
    expected_value: str | int | Decimal
    actual_value: str | int | Decimal
    description: str


class ProposedEntry(BaseModel):
    """Bút toán kế toán đề xuất."""

    entry_id: str | None = None
    debit_account: str  # 152 (Nguyên liệu), 156 (Hàng hoá), 1331 (Thuế GTGT)
    credit_account: str  # 331 (Phải trả người bán)
    amount: int = Field(gt=0)  # Số tiền bút toán: đồng
    description: str
    status: Literal["draft", "posted"] = "draft"


class ReconciliationResult(BaseModel):
    """Kết quả đối chiếu 3 bên: Hoá đơn - Đơn đặt hàng (PO) - Phiếu nhập kho."""

    status: Literal["matched", "mismatch", "duplicate", "missing_po", "error"]
    invoice_no: str | None = None
    po_no: str | None = None
    receipt_no: str | None = None
    issues: list[MatchIssue] = Field(default_factory=list)
    proposed_entries: list[ProposedEntry] = Field(default_factory=list)
    requires_attention: bool = False
    error_code: str | None = None
    notes: str = ""
    open_payment: dict[str, Any] | None = None  # đề nghị thanh toán đang mở của chính hoá đơn này


def validate_invoice_arithmetic(invoice: Invoice) -> list[str]:
    """Kiểm tra các ràng buộc số học của hoá đơn theo UC-04.md §6.

    Quy tắc ràng buộc:
    1. Tổng thành tiền các dòng = Cộng tiền hàng (subtotal)
    2. |subtotal * vat_rate - vat_amount| <= 1 đồng
    3. |subtotal + vat_amount - total_amount| <= 1 đồng

    Trả về:
        Danh sách mô tả các lỗi số học (rỗng nếu hợp lệ).
    """
    errors: list[str] = []

    items_sum = sum(item.amount for item in invoice.items)
    if items_sum != invoice.subtotal:
        errors.append(f"Subtotal mismatch: sum of line items ({items_sum:,} đ) != subtotal ({invoice.subtotal:,} đ)")

    expected_vat = round(Decimal(invoice.subtotal) * invoice.vat_rate)
    vat_diff = abs(expected_vat - invoice.vat_amount)
    if vat_diff > 1:
        errors.append(
            f"VAT amount mismatch: expected {expected_vat:,} đ "
            f"(subtotal {invoice.subtotal:,} đ * rate {invoice.vat_rate}), "
            f"got {invoice.vat_amount:,} đ (diff: {vat_diff:,} đ)"
        )

    expected_total = invoice.subtotal + invoice.vat_amount
    total_diff = abs(expected_total - invoice.total_amount)
    if total_diff > 1:
        errors.append(
            f"Total amount mismatch: expected {expected_total:,} đ "
            f"(subtotal {invoice.subtotal:,} đ + vat {invoice.vat_amount:,} đ), "
            f"got {invoice.total_amount:,} đ (diff: {total_diff:,} đ)"
        )

    return errors
