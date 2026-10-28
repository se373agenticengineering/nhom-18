"""Đối chiếu số, ngày, giờ, ID trong câu trả lời với dữ liệu đã có nguồn (slide buổi 3, trang 56–59).

Nguồn hợp lệ: kết quả tool đã nhận, tin nhắn của người dùng và ràng buộc của yêu cầu.
Mảnh nào không có trong nguồn thì coi là bịa ("1.250.000đ → không có nguồn ✗").
Đây là sensor computational: xác định, không tốn token.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

# Thứ tự quan trọng: tách ngày/giờ/ID trước để chữ số bên trong không bị đếm lại là số.
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY_DATE = re.compile(r"(?<![\d.,])(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b")
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\b")
# ID: có cả chữ lẫn số, bắt đầu bằng chữ — ORD-88123, INV-2026-001, emp_017, VN122
_ID = re.compile(r"\b[A-Za-z][A-Za-z0-9_-]*\d[A-Za-z0-9_-]*\b")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


class Claim(BaseModel):
    kind: str  # date | time | id | number
    text: str
    keys: set[str]


def _date_keys(day: str, month: str, year: str | None) -> set[str]:
    d, m = int(day), int(month)
    if not (1 <= d <= 31 and 1 <= m <= 12):
        return set()
    keys = {f"{d:02d}/{m:02d}"}
    if year:
        keys.add(f"{d:02d}/{m:02d}/{year}")
    return keys


def _number_keys(token: str) -> set[str]:
    """Các cách hiểu một chuỗi số: '1.250.000' → 1250000; '4.2' → 42 hoặc 4.2."""
    keys = {token.replace(".", "").replace(",", "").lstrip("0") or "0"}
    for sep, other in ((".", ","), (",", ".")):
        if token.count(sep) == 1 and other not in token:
            try:
                keys.add(str(Decimal(token.replace(",", ".")).normalize()))
            except InvalidOperation:
                pass
    return keys


_PATTERNS: list[tuple[re.Pattern[str], str, Callable[[re.Match[str]], set[str]]]] = [
    (_ISO_DATE, "date", lambda m: _date_keys(m[3], m[2], m[1])),
    (_DMY_DATE, "date", lambda m: _date_keys(m[1], m[2], m[3])),
    (_TIME, "time", lambda m: {f"{int(m[1]):02d}:{m[2]}"} if int(m[1]) < 24 else set()),
    (_ID, "id", lambda m: {m[0].lower()}),
    (_NUMBER, "number", lambda m: _number_keys(m[0])),
]


def extract_claims(text: str) -> list[Claim]:
    claims: list[Claim] = []
    for pattern, kind, to_keys in _PATTERNS:
        for m in pattern.finditer(text):
            keys = to_keys(m)
            if keys:
                claims.append(Claim(kind=kind, text=m[0], keys=keys))
        text = pattern.sub(" ", text)
    return claims


def _leaves(value: Any) -> Iterable[str]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _leaves(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _leaves(v)
    elif value is not None:
        yield str(value)


def source_keys(sources: Iterable[Any]) -> set[str]:
    keys: set[str] = set()
    for leaf in _leaves(list(sources)):
        for claim in extract_claims(leaf):
            keys |= claim.keys
        # Phía nguồn hiểu rộng: mọi dãy số đều tính, để "năm 2026" khớp được "2026-09-06".
        for m in _NUMBER.finditer(leaf):
            keys |= _number_keys(m[0])
    return keys


def unsourced_claims(answer: str, sources: Iterable[Any]) -> list[Claim]:
    """Các mảnh số / ngày / giờ / ID trong `answer` không tìm thấy trong `sources`."""
    known = source_keys(sources)
    return [c for c in extract_claims(answer) if not c.keys & known]
