"""Finance Agent package cho hệ thống Business Ops Agent (Cà phê Gỗ Mộc).

Quản lý hoá đơn, đối chiếu 3 bên (UC-04), OCR và bút toán sổ cái.
"""

from opsagent.finance.extractor import (
    extract_invoice,
    parse_invoice_text_deterministic,
    unwrap_untrusted_data,
)
from opsagent.finance.ocr import ocr_invoice, wrap_untrusted_data
from opsagent.finance.schemas import (
    ArithmeticValidationError,
    Invoice,
    InvoiceItem,
    MatchIssue,
    ProposedEntry,
    validate_invoice_arithmetic,
)

__all__ = [
    "ArithmeticValidationError",
    "Invoice",
    "InvoiceItem",
    "MatchIssue",
    "ProposedEntry",
    "extract_invoice",
    "ocr_invoice",
    "parse_invoice_text_deterministic",
    "unwrap_untrusted_data",
    "validate_invoice_arithmetic",
    "wrap_untrusted_data",
]
