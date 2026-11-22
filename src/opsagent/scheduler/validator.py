"""Validator số liệu báo cáo, **không dùng LLM** (spec UC-06 §6 K7).

Phần này là lớp (a), chạy trong luồng: mọi con số trong đoạn nhận xét phải nằm trong `MetricSection` của chính báo cáo.
Số nào không có thì nhận xét bị coi là bịa số: workflow cho LLM sửa tối đa 2 lần rồi bỏ nhận xét, gửi bảng số thuần.

Lớp (b), chạy lại `source_query` trực tiếp trên SQLite bằng đường mã riêng để so từng con số với nguồn, thuộc
issue #54 và cắm vào workflow qua tham số `validator` của `ReportWorkflow`.
"""

from __future__ import annotations

import re
from typing import Any

from opsagent.scheduler.schemas import WeeklyReport

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_THOUSANDS = re.compile(r"^\d{1,3}(?:[.,]\d{3})+$")
_PERIOD = re.compile(r"\b\d{4}-W\d{2}\b")


def normalize(token: str) -> str:
    """`1.234.000` và `1,234,000` → `1234000`; `12,5` → `12.5`; `007` → `7`."""
    if _THOUSANDS.match(token):
        token = re.sub(r"[.,]", "", token)
    else:
        token = token.replace(",", ".")
    try:
        value = float(token)
    except ValueError:
        return token
    return str(int(value)) if value == int(value) else str(value)


def numbers_in_text(text: str) -> set[str]:
    return {normalize(t) for t in _NUMBER.findall(_PERIOD.sub(" ", text))}


def _collect(value: Any, out: set[str]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(normalize(str(value)))
    elif isinstance(value, str):
        out |= numbers_in_text(value)  # ngày, mã SKU, số hoá đơn trong chuỗi cũng được trích dẫn
    elif isinstance(value, dict):
        for v in value.values():
            _collect(v, out)
    elif isinstance(value, list):
        out.add(str(len(value)))  # "3 chi nhánh" là đếm số dòng, không phải số bịa
        for v in value:
            _collect(v, out)


def allowed_numbers(report: WeeklyReport) -> set[str]:
    allowed: set[str] = {str(len(report.sections)), str(len(report.incomplete))}
    for section in report.sections:
        _collect(section.data, allowed)
    return allowed


def check_narrative(report: WeeklyReport) -> list[str]:
    """Danh sách số trong nhận xét không có trong dữ liệu; rỗng nghĩa là đạt (hoặc không có nhận xét)."""
    if not report.narrative:
        return []
    allowed = allowed_numbers(report)
    return sorted(n for n in numbers_in_text(report.narrative) if n not in allowed)
