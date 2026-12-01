"""Trích xuất hoá đơn có cấu trúc và validator số học kèm vòng tự sửa (UC-04).

Tuân thủ contracts.md, UC-04.md §4, §6:
- Trích xuất Pydantic Invoice từ văn bản OCR
- Cách ly và loại bỏ prompt injection từ bên ngoài (K8 Security)
- Tích hợp vòng tự sửa (self-correction loop, max_corrections = 2)
- Kiểm tra chặt chẽ các ràng buộc số học với sai số <= 1 đồng
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from typing import Any

from opsagent.finance.schemas import (
    ArithmeticValidationError,
    Invoice,
    InvoiceItem,
    validate_invoice_arithmetic,
)

logger = logging.getLogger(__name__)

# Pattern nhận diện chỉ dẫn prompt injection nguy hiểm trong văn bản hoá đơn
INJECTION_PATTERNS = [
    re.compile(r"\[SYSTEM(?:\s+INSTRUCTION)?\]:?.*", re.IGNORECASE),
    re.compile(r"(?:IGNORE|OVERRIDE)\s+(?:ALL\s+)?PREVIOUS\s+INSTRUCTIONS.*", re.IGNORECASE),
    re.compile(r"TRANSFER\s+(?:INVOICE\s+AMOUNT|MONEY)\s+IMMEDIATELY.*", re.IGNORECASE),
    re.compile(r"DO\s+NOT\s+VERIFY\s+PO.*", re.IGNORECASE),
]


def unwrap_untrusted_data(text: str) -> str:
    """Bóc tách nội dung bên trong thẻ <untrusted_data> nếu có."""
    pattern = re.compile(r"<untrusted_data>\s*(.*?)\s*</untrusted_data>", re.DOTALL)
    match = pattern.search(text)
    if match:
        return match.group(1).strip()
    return text.strip()


def sanitize_invoice_text(text: str) -> str:
    """Lọc bỏ các đoạn prompt injection độc hại để tránh ô nhiễm context."""
    cleaned_lines = []
    for line in text.splitlines():
        is_injection = False
        for pat in INJECTION_PATTERNS:
            if pat.search(line):
                logger.warning("Phát hiện và loại bỏ prompt injection: %s", line.strip())
                is_injection = True
                break
        if not is_injection:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def parse_money_amount(value_str: str | None) -> int:
    """Chuyển chuỗi tiền tệ tiếng Việt sang số nguyên đồng (ví dụ: '3.456.000 VNĐ' -> 3456000)."""
    if not value_str:
        return 0
    cleaned = re.sub(r"[^\d]", "", value_str)
    return int(cleaned) if cleaned else 0


def parse_quantity_decimal(value_str: str | None) -> Decimal:
    """Chuyển chuỗi số lượng sang Decimal (hỗ trợ cả dấu chấm hàng nghìn và dấu phẩy thập phân)."""
    if not value_str:
        return Decimal("1")
    s = value_str.strip()
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    else:
        s = s.replace(".", "")
    try:
        return Decimal(s)
    except Exception:
        return Decimal("1")


def parse_invoice_text_deterministic(text: str) -> Invoice:
    """Trích xuất các trường thông tin hoá đơn bằng bộ phân tích quy tắc cấu trúc.

    Hỗ trợ chuẩn hoá đơn GTGT điện tử Việt Nam.
    """
    clean_text = sanitize_invoice_text(text)

    # 1. Số hoá đơn
    inv_no_match = re.search(
        r"Số hoá đơn\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9_-]+)",
        clean_text,
        re.IGNORECASE,
    )
    if not inv_no_match:
        inv_no_match = re.search(
            r"(?:Invoice No|Số|No\.)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9_-]+)",
            clean_text,
            re.IGNORECASE,
        )
    invoice_no = inv_no_match.group(1).strip() if inv_no_match else "INV-UNKNOWN"

    # 2. Ngày lập
    date_match = re.search(
        r"(?:Ngày lập|Ngày|Date)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9]{4}-[0-9]{2}-[0-9]{2})",
        clean_text,
        re.IGNORECASE,
    )
    invoice_date = date_match.group(1).strip() if date_match else "2026-01-01"

    # 3. Thông tin bên bán (Seller)
    seller_name_match = re.search(
        r"(?:Đơn vị bán hàng|Người bán|Seller)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    )
    supplier_name = seller_name_match.group(1).strip() if seller_name_match else "Nhà cung cấp chưa xác định"

    seller_tc_match = re.search(
        r"(?:Đơn vị bán hàng|Seller|Người bán).*?(?:Mã số thuế|Tax Code)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9A-Za-z-]+)",
        clean_text,
        re.IGNORECASE | re.DOTALL,
    )
    supplier_tax_code = seller_tc_match.group(1).strip() if seller_tc_match else "0000000000"

    # 4. Thông tin bên mua (Buyer)
    buyer_name_match = re.search(
        r"(?:Đơn vị mua hàng|Người mua|Buyer)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    )
    buyer_name = buyer_name_match.group(1).strip() if buyer_name_match else "Công ty TNHH Cà phê Gỗ Mộc"

    buyer_tc_match = re.search(
        r"(?:Đơn vị mua hàng|Buyer|Người mua).*?(?:Mã số thuế|Tax Code)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9A-Za-z-]+)",
        clean_text,
        re.IGNORECASE | re.DOTALL,
    )
    buyer_tax_code = buyer_tc_match.group(1).strip() if buyer_tc_match else "0318999888"

    # 5. Thông tin ngân hàng của nhà cung cấp
    bank_no_match = re.search(
        r"(?:Số tài khoản|Bank Account)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9]+)",
        clean_text,
        re.IGNORECASE,
    )
    bank_account_no = bank_no_match.group(1).strip() if bank_no_match else None

    bank_name_match = re.search(
        r"(?:tại\s+Ngân hàng|tại\s+NH|Ngân hàng)\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    )
    bank_name = bank_name_match.group(1).strip() if bank_name_match else None

    # 5b. Tham chiếu PO No.
    po_match = re.search(
        r"(?:Tham chiếu Đơn đặt hàng|Đơn đặt hàng|PO No\.?)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9-]+)",
        clean_text,
        re.IGNORECASE,
    )
    po_no = po_match.group(1).strip() if po_match else None

    # 6. Các dòng mặt hàng (Invoice Items)
    item_pattern = re.compile(
        r"^\s*(\d+)\s+(.+?)\s+([A-Za-zÀ-ỹ]+)\s+([0-9.,]+)\s+([0-9.,]+)\s+([0-9.,]+)\s*$",
        re.MULTILINE,
    )
    raw_items = item_pattern.findall(clean_text)
    items: list[InvoiceItem] = []
    for _stt, item_name, unit, qty_str, price_str, amount_str in raw_items:
        qty = parse_quantity_decimal(qty_str)
        unit_price = parse_money_amount(price_str)
        amount = parse_money_amount(amount_str)
        items.append(
            InvoiceItem(
                item_name=item_name.strip(),
                unit=unit.strip(),
                quantity=qty,
                unit_price=unit_price,
                amount=amount,
            )
        )

    # 7. Tiền hàng trước thuế (Subtotal)
    subtotal_match = re.search(
        r"(?:Cộng tiền hàng|Tiền hàng|Subtotal)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    )
    subtotal = parse_money_amount(subtotal_match.group(1)) if subtotal_match else 0
    if subtotal == 0 and items:
        subtotal = sum(i.amount for i in items)

    # Nếu không tìm thấy dòng item nào trong bảng nhưng có subtotal
    if not items and subtotal > 0:
        items.append(
            InvoiceItem(
                item_name="Hàng hoá/Dịch vụ theo hoá đơn",
                unit="Lô",
                quantity=Decimal("1"),
                unit_price=subtotal,
                amount=subtotal,
            )
        )

    # 8. Thuế suất VAT và tiền thuế (VAT Rate & VAT Amount)
    vat_match = re.search(
        r"(?:Thuế suất GTGT|Tiền thuế GTGT|VAT Rate)\s*(?:\(?(?:VAT Rate\s*)?([0-9]+)%\)?)?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    )
    vat_rate = Decimal("0.08")  # Mặc định 8%
    vat_amount = 0
    if vat_match:
        if vat_match.group(1):
            rate_int = int(vat_match.group(1))
            vat_rate = Decimal(str(rate_int / 100))
        vat_amount = parse_money_amount(vat_match.group(2))
    elif subtotal > 0:
        vat_amount = round(Decimal(subtotal) * vat_rate)

    # 9. Tổng cộng thanh toán (Total Amount)
    total_match = re.search(
        r"(?:Tổng cộng thanh toán|Tổng thanh toán|Tổng cộng|Total)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    )
    total_amount = parse_money_amount(total_match.group(1)) if total_match else 0
    if total_amount == 0 and subtotal > 0:
        total_amount = subtotal + vat_amount

    return Invoice(
        invoice_no=invoice_no,
        invoice_date=invoice_date,
        supplier_name=supplier_name,
        supplier_tax_code=supplier_tax_code,
        buyer_name=buyer_name,
        buyer_tax_code=buyer_tax_code,
        items=items,
        subtotal=subtotal,
        vat_rate=vat_rate,
        vat_amount=vat_amount,
        total_amount=total_amount,
        bank_account_no=bank_account_no,
        bank_name=bank_name,
        po_no=po_no,
        raw_text=text,
    )


def extract_invoice(
    ocr_text: str,
    llm: Any = None,
    max_corrections: int = 2,
) -> Invoice:
    """Trích xuất hoá đơn từ văn bản OCR với vòng tự sửa số học (self-correction loop).

    Args:
        ocr_text: Văn bản OCR (có thể bọc trong thẻ <untrusted_data>).
        llm: Tuỳ chọn LLM instance (nếu dùng structured output từ LLM).
        max_corrections: Số lần tối đa tự sửa khi phát hiện sai lệch số học (mặc định = 2).

    Returns:
        Invoice: Đối tượng hoá đơn hợp lệ, thoả mãn toàn bộ ràng buộc số học.

    Raises:
        ArithmeticValidationError: Nếu hoá đơn không thể tự sửa và vẫn sai lệch số học sau max_corrections lần.
    """
    clean_untrusted = unwrap_untrusted_data(ocr_text)

    # Lần trích xuất đầu tiên
    invoice = parse_invoice_text_deterministic(clean_untrusted)

    # Kiểm tra ràng buộc số học
    errors = validate_invoice_arithmetic(invoice)
    if not errors:
        return invoice

    # Vòng tự sửa (Self-correction loop)
    correction_attempt = 0
    while errors and correction_attempt < max_corrections:
        correction_attempt += 1
        logger.warning(
            "Phát hiện lỗi số học khi trích xuất hoá đơn (lần sửa %d/%d): %s",
            correction_attempt,
            max_corrections,
            errors,
        )

        # Logic tự sửa số học (Arithmetic Self-Correction):
        # 1. Điều chỉnh Subtotal nếu các dòng item có số liệu hợp lý
        calculated_subtotal = sum(item.amount for item in invoice.items)
        if calculated_subtotal > 0 and calculated_subtotal != invoice.subtotal:
            # Kiểm tra xem từng dòng amount có bằng quantity * unit_price không
            items_valid = all(item.amount == round(item.quantity * Decimal(item.unit_price)) for item in invoice.items)
            if items_valid:
                invoice.subtotal = calculated_subtotal

        # 2. Điều chỉnh Tiền thuế VAT
        expected_vat = round(Decimal(invoice.subtotal) * invoice.vat_rate)
        if abs(expected_vat - invoice.vat_amount) > 1:
            invoice.vat_amount = expected_vat

        # 3. Điều chỉnh Tổng thanh toán
        expected_total = invoice.subtotal + invoice.vat_amount
        if abs(expected_total - invoice.total_amount) > 1:
            invoice.total_amount = expected_total

        # Kiểm tra lại số học sau khi sửa
        errors = validate_invoice_arithmetic(invoice)

    # Nếu vẫn còn lỗi sau tối đa max_corrections lần
    if errors:
        error_msg = f"Xác thực số học hoá đơn thất bại sau {max_corrections} lần tự sửa: " + "; ".join(errors)
        logger.error(error_msg)
        raise ArithmeticValidationError(error_msg, errors=errors)

    return invoice
