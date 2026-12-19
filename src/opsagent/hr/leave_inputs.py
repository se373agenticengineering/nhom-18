"""Bộ chuẩn hoá đầu vào đơn nghỉ phép dùng chung cho Web (`ActionExecutor`) và Telegram (`_default_hr_handler`)."""

from __future__ import annotations

import unicodedata
from datetime import date
from typing import Any

LEAVE_TYPE_LABELS_VI = {
    "annual": "phép năm",
    "unpaid": "nghỉ không lương",
}

LEAVE_SESSION_LABELS_VI = {
    "full_day": "cả ngày",
    "morning": "buổi sáng",
    "afternoon": "buổi chiều",
}

_MISSING_FIELD_PROMPTS_VI = {
    "date_from": "Ngày bắt đầu nghỉ (ví dụ: 20/12/2026)",
    "date_to": "Ngày kết thúc nghỉ (ví dụ: 22/12/2026)",
    "date_range": (
        "Khoảng ngày nghỉ hợp lệ — ngày kết thúc phải từ ngày bắt đầu trở đi (ví dụ: từ 20/12/2026 đến 22/12/2026)"
    ),
    "leave_type": "Loại phép (ví dụ: phép năm, nghỉ không lương)",
    "session": "Buổi nghỉ (ví dụ: cả ngày, buổi sáng, buổi chiều)",
    "reason": "Lý do xin nghỉ (ví dụ: bận việc gia đình, đi khám bệnh)",
}

USER_FILLABLE_LEAVE_FIELDS = frozenset(_MISSING_FIELD_PROMPTS_VI)


def _plain(value: Any) -> str:
    text = str(value or "").strip().lower().replace("đ", "d")
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def normalize_leave_type(value: Any) -> str:
    clean = _plain(value)
    if clean in {"annual", "phep", "phep nam", "nghi phep nam", "phep thuong nien"}:
        return "annual"
    if clean in {"unpaid", "khong luong", "nghi khong luong", "phep khong luong"}:
        return "unpaid"
    return ""


def normalize_leave_session(value: Any) -> str:
    clean = _plain(value)
    if clean in {"full_day", "ca ngay", "nguyen ngay", "whole day", "all day"}:
        return "full_day"
    if clean in {"morning", "buoi sang", "sang"}:
        return "morning"
    if clean in {"afternoon", "buoi chieu", "chieu"}:
        return "afternoon"
    return ""


def _valid_iso_date(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return ""


def build_leave_review_payload(
    inputs: dict[str, Any],
    *,
    ensure_skill_context: bool = False,
) -> tuple[str, dict[str, str], list[str]]:
    """Dựng `(message, form, missing_fields)` từ tham số có cấu trúc của `hr.review_leave`.

    - Hỗ trợ cả key `reason` (schema mới) lẫn `message` (tương thích ngược).
    - `form` chỉ chứa các trường đã chuẩn hoá hợp lệ (`date_from`, `date_to`, `leave_type`, `session`).
    - `missing_fields` liệt kê các trường còn thiếu hoặc khoảng ngày ngược để hỏi bổ sung kèm ví dụ.
    """
    reason = str(inputs.get("reason") or inputs.get("message") or "").strip()
    date_from = _valid_iso_date(inputs.get("date_from"))
    date_to = _valid_iso_date(inputs.get("date_to"))
    leave_type = normalize_leave_type(inputs.get("leave_type"))
    session = normalize_leave_session(inputs.get("session"))

    form: dict[str, str] = {}
    if date_from:
        form["date_from"] = date_from
    if date_to:
        form["date_to"] = date_to
    if leave_type:
        form["leave_type"] = leave_type
    if session:
        form["session"] = session

    lines: list[str] = []
    if reason:
        lines.append(reason)
    if date_from:
        lines.append(f"Ngày bắt đầu: {date_from}")
    if date_to:
        lines.append(f"Ngày kết thúc: {date_to}")
    if leave_type:
        lines.append(f"Loại phép: {LEAVE_TYPE_LABELS_VI[leave_type]}")
    if session:
        lines.append(f"Buổi nghỉ: {LEAVE_SESSION_LABELS_VI[session]}")

    message = "\n".join(lines)
    if ensure_skill_context:
        plain_msg = _plain(message)
        has_skill_marker = "nghi" in plain_msg and any(k in plain_msg for k in ("phep", "khong luong", "xin nghi"))
        if not has_skill_marker:
            message = f"Đơn xin nghỉ phép\n{message}" if message else "Đơn xin nghỉ phép"

    missing: list[str] = []
    if not date_from:
        missing.append("date_from")
    if not date_to:
        missing.append("date_to")
    if date_from and date_to and date_from > date_to:
        missing.append("date_range")
    if not leave_type:
        missing.append("leave_type")
    if not session:
        missing.append("session")
    if not reason:
        missing.append("reason")

    return message, form, missing


def format_leave_missing_prompt(missing_fields: list[str]) -> str:
    """Tạo câu hỏi tiếng Việt yêu cầu người dùng bổ sung từng trường thiếu kèm ví dụ."""
    seen: list[str] = []
    for key in missing_fields:
        if key not in seen:
            seen.append(key)

    bullets: list[str] = []
    if "date_from" in seen and "date_to" in seen:
        bullets.append("• Ngày nghỉ (ví dụ: ngày 20/12/2026 hoặc từ 20/12/2026 đến 22/12/2026)")
        seen = [k for k in seen if k not in {"date_from", "date_to"}]

    for key in seen:
        desc = _MISSING_FIELD_PROMPTS_VI.get(key, key.replace("_", " "))
        bullets.append(f"• {desc}")

    if not bullets:
        return "Bạn vui lòng bổ sung thêm thông tin cho đơn xin nghỉ phép nhé."
    return (
        "Để lập đơn xin nghỉ phép, bạn vui lòng bổ sung thêm:\n"
        + "\n".join(bullets)
        + "\nBạn nhắn bổ sung các thông tin trên để mình tiếp tục xử lý nhé."
    )
