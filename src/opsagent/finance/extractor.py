"""Trích xuất hoá đơn có cấu trúc và validator số học kèm vòng tự sửa (UC-04).

Tuân thủ contracts.md, UC-04.md §4, §6:
- Trích xuất Pydantic Invoice từ văn bản OCR (bọc trong `<untrusted_data>`)
- Không điền giá trị giả khi thiếu trường (giữ `None` + liệt kê `missing_fields`)
- Không bao giờ ghi đè số liệu `subtotal`, `vat_amount`, `total_amount` để che giấu hoá đơn sai
- Khi số học lệch: gọi LLM đọc lại tối đa `max_corrections=2` lần kèm phản hồi lỗi chi tiết;
  nếu không có LLM hoặc vẫn sai sau 2 lần -> giữ nguyên số đọc được và raise `ArithmeticValidationError`
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from decimal import Decimal
from typing import Any

from opsagent.finance.schemas import (
    ArithmeticValidationError,
    Invoice,
    InvoiceItem,
    validate_invoice_arithmetic,
)

logger = logging.getLogger(__name__)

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
    """Lọc các dòng injection khỏi bộ phân tích regex và cắt ngắn log an toàn."""
    cleaned_lines = []
    for line in text.splitlines():
        if any(pat.search(line) for pat in INJECTION_PATTERNS):
            snippet = line.strip()[:80]
            logger.warning("Phát hiện và loại bỏ prompt injection (truncated): %s...", snippet)
            continue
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

    Thiếu trường nào sẽ giữ `None` và ghi vào `missing_fields`, không bịa dữ liệu giả.
    """

    def _plain_no_accents(s: str) -> str:
        s = s.lower().replace("đ", "d")
        return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))

    clean_text = sanitize_invoice_text(text)
    plain_text = _plain_no_accents(clean_text)
    party_headers = list(
        re.finditer(
            r"^[ \t]*(?:[0-9]+[.)][ \t]*)?"
            r"(don vi ban hang|nguoi ban|seller|don vi mua hang|nguoi mua|buyer)\b",
            plain_text,
            re.M,
        )
    )
    party_tax_codes: dict[str, set[str]] = {"seller": set(), "buyer": set()}
    for index, header in enumerate(party_headers):
        end = party_headers[index + 1].start() if index + 1 < len(party_headers) else len(plain_text)
        codes = re.findall(
            r"(?:\bma\s+s[oe]\s+th[ue]e?|\bmst|\btax\s*code)\s*(?:\([^)]*\))?\s*[:.]?\s*(\d[0-9A-Za-z-]*)",
            plain_text[header.end() : end],
        )
        party = "seller" if header[1] in {"don vi ban hang", "nguoi ban", "seller"} else "buyer"
        party_tax_codes[party].update(code.upper() for code in codes)
    unique_tax_codes = {party: next(iter(codes)) for party, codes in party_tax_codes.items() if len(codes) == 1}
    missing_fields: list[str] = []
    assumptions: list[str] = []

    inv_no_match = re.search(
        r"Số hoá đơn\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9_-]+)",
        clean_text,
        re.IGNORECASE,
    )
    if not inv_no_match:
        inv_no_match = re.search(
            r"(?:Invoice No|No\.|^\s*Số\s*:)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9_-]+)",
            clean_text,
            re.IGNORECASE | re.MULTILINE,
        )
    if not inv_no_match:
        inv_no_match = re.search(
            r"^\s*S[ốo]\s*[:\.]\s*([A-Za-z0-9_-]+)",
            clean_text,
            re.IGNORECASE | re.MULTILINE,
        )
    if not inv_no_match:
        inv_no_match = re.search(
            r"(?:so hoa don|^\s*s[oe]\s*[:\.])\s*(?:\([^\)]*\))?\s*[:\.]?\s*([A-Za-z0-9_-]+)",
            plain_text,
            re.IGNORECASE | re.MULTILINE,
        )
    invoice_no = inv_no_match.group(1).strip().upper() if inv_no_match else None
    if not invoice_no:
        missing_fields.append("invoice_no")

    date_match = re.search(
        r"(?:Ngày lập|Ngày|Date)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9]{4}-[0-9]{2}-[0-9]{2})",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:ngay lap|ngay|date)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9]{4}-[0-9]{2}-[0-9]{2})",
        plain_text,
    )
    invoice_date = date_match.group(1).strip() if date_match else None
    if not invoice_date:
        missing_fields.append("invoice_date")

    seller_name_match = re.search(
        r"(?:Đơn vị b[aá]n h[aà]ng|Người b[aá]n|Seller)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:don vi ban hang|nguoi ban|seller)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        plain_text,
    )
    supplier_name = seller_name_match.group(1).strip() if seller_name_match else None
    if not supplier_name:
        missing_fields.append("supplier_name")

    supplier_tax_code = unique_tax_codes.get("seller")
    if not supplier_tax_code:
        missing_fields.append("supplier_tax_code")

    buyer_name_match = re.search(
        r"(?:Đơn vị mua hàng|Người mua|Buyer)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:don vi mua hang|nguoi mua|buyer)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([^\n\r]+)",
        plain_text,
    )
    buyer_name = buyer_name_match.group(1).strip() if buyer_name_match else None
    if not buyer_name:
        missing_fields.append("buyer_name")

    buyer_tax_code = unique_tax_codes.get("buyer")
    if not buyer_tax_code:
        missing_fields.append("buyer_tax_code")

    bank_no_match = re.search(
        r"(?:Số tài khoản|STK|Bank Account)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9A-Za-z-]+)",
        clean_text,
        re.IGNORECASE,
    )
    bank_account_no = bank_no_match.group(1).strip() if bank_no_match else None

    bank_name_match = re.search(
        r"(?:t[ạa]i\s+Ng[âa]n h[aà]ng|t[ạa]i\s+NH|Ng[âa]n h[aà]ng)\s*[:\.]?\s*([^\n\r]+)",
        clean_text,
        re.IGNORECASE,
    )
    bank_name = bank_name_match.group(1).strip() if bank_name_match else None

    po_match = re.search(
        r"(?:Tham chiếu Đơn đặt hàng|Đơn đặt hàng|PO No\.?)\s*(?:\([^\)]*\))?\s*[:\.]\s*(PO-[A-Z0-9-]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:tham chieu don dat hang|don dat hang|po no\.?)\s*(?:\([^\)]*\))?\s*[:\.]?\s*(po-[a-z0-9-]+)",
        plain_text,
    )
    po_no = po_match.group(1).strip().upper() if po_match else None

    item_pattern = re.compile(
        r"^\s*(?:(\d+)\s+)?(.+?)\s+([A-Za-zÀ-ỹ]+)\s+([0-9.,]+)\s+([0-9.,]+)\s+([0-9.,]+)\s*$",
        re.MULTILINE,
    )

    _SUMMARY_PREFIXES = ("cong", "tong", "thue", "vat", "subtotal", "total", "tien thue", "ten hang")
    raw_items = item_pattern.findall(clean_text)
    items: list[InvoiceItem] = []
    for stt, item_name, unit, qty_str, price_str, amount_str in raw_items:
        clean_name = item_name.strip()
        if not stt and _plain_no_accents(clean_name).startswith(_SUMMARY_PREFIXES):
            continue
        unit_price = parse_money_amount(price_str)
        amount = parse_money_amount(amount_str)
        qty_dec = parse_quantity_decimal(qty_str)
        if (
            re.fullmatch(r"\d{1,3}(?:,\d{3})+", qty_str.strip())
            and round(qty_dec * unit_price) != amount
            and round(Decimal(qty_str.strip().replace(",", "")) * unit_price) == amount
        ):
            qty_dec = Decimal(qty_str.strip().replace(",", ""))
        items.append(
            InvoiceItem(
                item_name=clean_name,
                unit=unit.strip(),
                quantity=qty_dec,
                unit_price=unit_price,
                amount=amount,
            )
        )

    plain_text = _plain_no_accents(clean_text)
    subtotal_match = re.search(
        r"(?:C[ộo]ng ti[ềe]n h[aà]ng|Ti[ềe]n h[aà]ng|Subtotal)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:cong tien hang|tien hang|subtotal)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        plain_text,
    )
    if subtotal_match:
        subtotal = parse_money_amount(subtotal_match.group(1))
    else:
        subtotal = 0
        missing_fields.append("subtotal")

    rate_match = re.search(
        r"(?:Thuế suất GTGT|VAT Rate)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9]+)\s*%",
        clean_text,
        re.IGNORECASE,
    )
    amt_match = re.search(
        r"(?:Tiền thuế GTGT|VAT Amount)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:tien thue gtgt|vat amount)\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        plain_text,
    )
    combined_vat_match = re.search(
        r"(?:Thuế suất GTGT|Tiền thuế GTGT|VAT Rate)\s*"
        r"(?:\(?(?:VAT Rate\s*)?([0-9]+)%\)?)?\s*[:\.]?\s*([0-9.,]+)(?!\s*%)",
        clean_text,
        re.IGNORECASE,
    )

    vat_rate = Decimal("0.08")
    vat_amount = 0
    if rate_match:
        vat_rate = Decimal(str(int(rate_match.group(1)) / 100))
    elif combined_vat_match and combined_vat_match.group(1):
        vat_rate = Decimal(str(int(combined_vat_match.group(1)) / 100))
    else:
        assumptions.append("vat_rate defaulted to 0.08 (not explicitly found in text)")

    if amt_match:
        vat_amount = parse_money_amount(amt_match.group(1))
    elif combined_vat_match:
        vat_amount = parse_money_amount(combined_vat_match.group(2))

    total_match = re.search(
        r"(?:T[ổôo]ng c[ộo]ng thanh to[aá]n|T[ổôo]ng thanh to[aá]n|T[ổôo]ng c[ộo]ng|Total)"
        r"\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        clean_text,
        re.IGNORECASE,
    ) or re.search(
        r"(?:t[oe]ng c[oe]ng thanh toan|t[oe]ng thanh toan|t[oe]ng c[oe]ng|total)"
        r"\s*(?:\([^\)]*\))?\s*[:\.]?\s*([0-9.,]+)",
        plain_text,
    )
    if total_match:
        total_amount = parse_money_amount(total_match.group(1))
    else:
        total_amount = 0
        missing_fields.append("total_amount")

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
        missing_fields=missing_fields,
        assumptions=assumptions,
        raw_text=text,
    )


def _retry_with_llm(llm: Any, untrusted_block: str, errors: list[str]) -> Invoice | None:
    """Nhờ LLM đọc lại văn bản OCR kèm danh sách lỗi số học (không ghi đè số liệu)."""
    from pydantic import ValidationError

    prompt = (
        "Re-read the invoice inside <untrusted_data> and fix OCR misreads. "
        "Do NOT alter genuine invoice numbers; only correct misread digits from the text.\n"
        f"Arithmetic errors detected: {'; '.join(errors)}\n"
        f"{untrusted_block}"
    )
    if callable(llm):
        raw = llm(prompt)
    elif hasattr(llm, "generate"):
        resp = llm.generate([{"role": "user", "content": prompt}])
        raw = getattr(resp, "content", resp)
    elif hasattr(llm, "complete"):
        raw = llm.complete(prompt)
    else:
        return None
    try:
        if isinstance(raw, Invoice):
            return raw
        if isinstance(raw, dict):
            return Invoice(**raw)
        if isinstance(raw, str):
            return Invoice(**json.loads(raw))
    except (json.JSONDecodeError, ValidationError, ValueError, TypeError) as exc:
        logger.warning("LLM retry trả về dữ liệu không hợp lệ: %s", exc)
        return None
    return None


def extract_invoice(
    ocr_text: str,
    llm: Any = None,
    max_corrections: int = 2,
) -> Invoice:
    """Trích xuất hoá đơn từ văn bản OCR và kiểm tra ràng buộc số học.

    Khi số học lệch:
    - Nếu truyền `llm`: gọi LLM đọc lại tối đa `max_corrections` lần.
    - Không tự tính lại để ghi đè số liệu gốc trên hoá đơn; nếu vẫn lệch thì raise `ArithmeticValidationError`
      kèm `invoice` gốc đọc được để tầng đối chiếu/người dùng xử lý.
    """
    unwrapped = unwrap_untrusted_data(ocr_text)
    untrusted_block = f"<untrusted_data>\n{unwrapped}\n</untrusted_data>"

    invoice = parse_invoice_text_deterministic(unwrapped)
    errors = validate_invoice_arithmetic(invoice)

    attempt = 0
    while errors and llm is not None and attempt < max_corrections:
        attempt += 1
        logger.warning(
            "Phát hiện lỗi số học hoá đơn (lần đọc lại %d/%d): %s",
            attempt,
            max_corrections,
            errors,
        )
        retried = _retry_with_llm(llm, untrusted_block, errors)
        if retried is not None:
            retried.raw_text = ocr_text
            invoice = retried
            errors = validate_invoice_arithmetic(invoice)

    if errors:
        error_msg = f"Xác thực số học hoá đơn thất bại (sau {attempt}/{max_corrections} lần thử): " + "; ".join(errors)
        logger.error(error_msg)
        raise ArithmeticValidationError(error_msg, errors=errors, invoice=invoice)

    return invoice
