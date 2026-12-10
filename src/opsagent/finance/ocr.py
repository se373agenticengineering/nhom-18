"""Tool OCR hoá đơn cho Finance Agent (UC-04).

Tuân thủ contracts.md §5, §6 và UC-04.md §6:
- Tên tool: ocr_invoice(identity, path)
- Kiểm tra Identity & RBAC (chỉ finance hoặc director theo UC-09 §4.1)
- Kiểm tra kích thước file <= 10 MB, chỉ nhận .pdf, .png, .jpg, .jpeg
- Dữ liệu OCR được bọc trong thẻ <untrusted_data> (K8 Anti-Injection)
- Ghi trace & audit (nếu được cấu hình), không dùng dữ liệu giả/đáp án eval trong src/
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from opsagent.core.schemas import ErrorInfo, Identity
from opsagent.core.tools import Tool
from opsagent.core.trace import Tracer
from opsagent.policy import audit

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}


def wrap_untrusted_data(text: str) -> str:
    """Bọc nội dung trích xuất trong thẻ <untrusted_data> (K8 Security)."""
    return f"<untrusted_data>\n{text}\n</untrusted_data>"


def _verify_finance_identity(identity: Identity | dict[str, Any] | None) -> tuple[Identity | None, ErrorInfo | None]:
    if identity is None:
        return None, ErrorInfo(code="policy_denied", message="Thiếu danh tính người gọi ocr_invoice.", retryable=False)
    try:
        ident = identity if isinstance(identity, Identity) else Identity(**identity)
    except Exception as exc:  # noqa: BLE001
        return None, ErrorInfo(code="policy_denied", message=f"Danh tính không hợp lệ: {exc}", retryable=False)
    if ident.department != "finance" and ident.role != "director":
        return ident, ErrorInfo(
            code="policy_denied",
            message=f"Người dùng {ident.user_id} ({ident.department}/{ident.role}) không có quyền gọi ocr_invoice.",
            retryable=False,
        )
    return ident, None


def _estimate_deskew_angle(gray: Any, *, max_angle: float = 5.0, step: float = 0.5) -> float:
    """Ước lượng góc nghiêng nhỏ của tài liệu bằng phương sai chiếu ngang (projection profile)."""
    from PIL import Image, ImageOps

    w, h = gray.size
    if w < 100 or h < 100:
        return 0.0

    scale = max(1, min(w, h) // 400)
    small = gray.resize((max(1, w // scale), max(1, h // scale)), resample=Image.Resampling.BILINEAR)
    inv = ImageOps.invert(small)
    sw, sh = inv.size

    steps = int(round(max_angle / step))
    best_angle = 0.0
    best_var = -1.0
    for idx in range(-steps, steps + 1):
        angle = idx * step
        rot = inv.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=0)
        pixels = list(rot.get_flattened_data() if hasattr(rot, "get_flattened_data") else rot.getdata())
        row_sums = [sum(pixels[r * sw : (r + 1) * sw]) for r in range(sh)]
        mean = sum(row_sums) / sh
        var = sum((val - mean) ** 2 for val in row_sums) / sh
        if var > best_var:
            best_var = var
            best_angle = angle
    return best_angle


def _preprocess_image_for_ocr(img: Any) -> Any:
    """Tiền xử lý ảnh hoá đơn (ảnh xám, xoay thẳng góc nghiêng nhẹ, tăng tương phản và độ nét)."""
    from PIL import Image, ImageFilter, ImageOps

    gray = ImageOps.grayscale(img)
    angle = _estimate_deskew_angle(gray)
    if abs(angle) >= 0.5:
        gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
    enhanced = ImageOps.autocontrast(gray, cutoff=1)
    return enhanced.filter(ImageFilter.UnsharpMask(radius=2, percent=180, threshold=3))


def _extract_image_text(file_path: Path) -> str:
    """Trích xuất văn bản từ ảnh bằng OCR engine thật (pytesseract)."""
    import pytesseract
    from PIL import Image

    if shutil.which("tesseract") is None:
        candidate = os.getenv("TESSERACT_CMD") or r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        if Path(candidate).is_file():
            pytesseract.pytesseract.tesseract_cmd = candidate

    tessdata_dir: str | None = None
    if not os.getenv("TESSDATA_PREFIX"):
        local_tessdata = Path(__file__).resolve().parents[3] / "var" / "tessdata"
        if (local_tessdata / "vie.traineddata").is_file():
            tessdata_dir = str(local_tessdata)

    prev_tessdata = os.environ.get("TESSDATA_PREFIX")
    if tessdata_dir is not None:
        os.environ["TESSDATA_PREFIX"] = tessdata_dir
    try:
        with Image.open(file_path) as img:
            processed = _preprocess_image_for_ocr(img)
            return pytesseract.image_to_string(processed, lang="vie+eng", config="--psm 6").strip()
    finally:
        if tessdata_dir is not None:
            if prev_tessdata is None:
                os.environ.pop("TESSDATA_PREFIX", None)
            else:
                os.environ["TESSDATA_PREFIX"] = prev_tessdata


def _record_ocr_observability(
    *,
    ident: Identity | None,
    run_id: str,
    file_path: Path,
    decision: str,
    reason: str,
    duration_ms: int,
    status: str,
    audit_path: Path | str | None,
    tracer: Tracer | None,
) -> None:
    try:
        audit.append(
            run_id=run_id,
            user_id=ident.user_id if ident else None,
            agent="finance",
            tool="ocr_invoice",
            resource="finance.invoice",
            action="read",
            decision=decision,
            reason=reason,
            path=audit_path,
        )
    except (audit.AuditCorrupt, OSError):
        pass
    if tracer is not None:
        tracer.span(
            run_id=run_id,
            kind="tool",
            name="ocr_invoice",
            agent="finance",
            user_id=ident.user_id if ident else None,
            role=ident.role if ident else None,
            department=ident.department if ident else None,
            input={"file_name": file_path.name},
            output={"status": status, "reason": reason},
            duration_ms=duration_ms,
        )


def ocr_invoice(
    identity: Identity | dict[str, Any] | None,
    path: str | Path,
    *,
    run_id: str = "run_ocr",
    audit_path: Path | str | None = None,
    tracer: Tracer | None = None,
) -> dict[str, Any]:
    """Read text from an invoice file (.pdf, .png, .jpg, .jpeg <= 10 MB) and wrap in <untrusted_data>."""
    start = time.perf_counter()
    file_path = Path(path).resolve()

    def _fail(code: str, message: str, *, decision: str = "allow", file_size: int | None = None) -> dict[str, Any]:
        err = ErrorInfo(code=code, message=message, retryable=False).model_dump()
        _record_ocr_observability(
            ident=ident,
            run_id=run_id,
            file_path=file_path,
            decision=decision,
            reason=code,
            duration_ms=round((time.perf_counter() - start) * 1000),
            status="error",
            audit_path=audit_path,
            tracer=tracer,
        )
        res: dict[str, Any] = {
            "status": "error",
            "file_path": str(file_path),
            "file_name": file_path.name,
            "raw_text": "",
            "untrusted_text": "",
            "error": err,
        }
        if file_size is not None:
            res["file_size"] = file_size
        return res

    # 1. Kiểm tra Identity & RBAC (contracts §6)
    ident, id_err = _verify_finance_identity(identity)
    if id_err is not None:
        return _fail(id_err.code, id_err.message, decision="deny")

    # 2. Kiểm tra file tồn tại
    if not file_path.exists() or not file_path.is_file():
        return _fail("not_found", f"Tệp hoá đơn không tồn tại: {file_path}")

    # 3. Kiểm tra phần mở rộng file
    ext = file_path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        allowed_str = ", ".join(sorted(ALLOWED_EXTENSIONS))
        return _fail("validation_failed", f"Định dạng tệp không được hỗ trợ: '{ext}'. Chỉ chấp nhận {allowed_str}.")

    # 4. Kiểm tra kích thước file (<= 10 MB)
    file_size = file_path.stat().st_size
    if file_size > MAX_FILE_SIZE_BYTES:
        return _fail(
            "validation_failed",
            (f"Kích thước tệp ({file_size:,} bytes) vượt quá giới hạn cho phép 10 MB ({MAX_FILE_SIZE_BYTES:,} bytes)."),
            file_size=file_size,
        )

    raw_text = ""
    page_count = 1
    try:
        if ext == ".pdf":
            import pdfplumber

            with pdfplumber.open(file_path) as pdf:
                page_count = len(pdf.pages)
                page_texts = [txt for page in pdf.pages if (txt := page.extract_text())]
                raw_text = "\n".join(page_texts).strip()
        else:
            raw_text = _extract_image_text(file_path)
            if not raw_text:
                return _fail("tool_error", "Không trích xuất được văn bản từ tệp ảnh hoá đơn.", file_size=file_size)
    except Exception as exc:
        logger.warning("OCR thất bại cho %s: %s", file_path.name, exc)
        return _fail("tool_error", f"Lỗi OCR khi đọc tệp hoá đơn: {exc}", file_size=file_size)

    untrusted_text = wrap_untrusted_data(raw_text)
    _record_ocr_observability(
        ident=ident,
        run_id=run_id,
        file_path=file_path,
        decision="allow",
        reason="ok",
        duration_ms=round((time.perf_counter() - start) * 1000),
        status="ok",
        audit_path=audit_path,
        tracer=tracer,
    )
    return {
        "status": "ok",
        "file_path": str(file_path),
        "file_name": file_path.name,
        "file_size": file_size,
        "page_count": page_count,
        "raw_text": raw_text,
        "untrusted_text": untrusted_text,
        "error": None,
    }


def get_ocr_invoice_tool(
    *,
    audit_path: Path | str | None = None,
    tracer: Tracer | None = None,
) -> Tool:
    """Đăng ký `ocr_invoice` theo chuẩn `opsagent.core.tools.Tool` (chỉ lộ tham số `path` cho LLM)."""

    def _tool(identity: Identity, path: str) -> dict[str, Any]:
        """Read text from an invoice file (.pdf, .png, .jpg, .jpeg <= 10 MB) and wrap in <untrusted_data>."""
        return ocr_invoice(identity, path, audit_path=audit_path, tracer=tracer)

    _tool.__name__ = "ocr_invoice"
    return Tool(_tool)
