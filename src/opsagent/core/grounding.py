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
# ID: chữ + dấu nối + số (ORD-88123, INV-2026-001, emp_017) hoặc ≥2 chữ liền ≥3 số (VN122).
# Không coi là ID: Q3, B2B, UC01 — chữ số dính chữ kiểu này cũng không đếm là số (xem _NUMBER).
_ID = re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?:[A-Za-z]+[-_][A-Za-z0-9_-]+|[A-Za-z]{2,}\d{3,})\b")
_NUMBER = re.compile(r"(?<![A-Za-z\d])\d+(?:[.,]\d+)*")
# Số thứ tự đầu dòng của danh sách: "1. ...", "2) ..."
_ORDINAL = re.compile(r"(?m)^\s*\d{1,2}[.)](?=\s)")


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
    text = _ORDINAL.sub(" ", text)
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


def _number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def derived_keys(sources: Iterable[Any]) -> set[str]:
    """Số tính được từ nguồn mà không cần model tự cộng nhẩm, chỉ xét danh sách ở CẤP GỐC của
    mỗi nguồn (nguồn là danh sách, hoặc giá trị trực tiếp của dict nguồn): số phần tử ("3 chi
    nhánh thiếu") và tổng từng trường số của danh sách bản ghi (tổng tiền hoá đơn).
    Danh sách lồng sâu hơn không được đếm, để các số nhỏ (2, 3, 5…) không tự động "có nguồn".
    Phép tính khác (hiệu, tỉ lệ, trung bình) thì tool phải trả sẵn."""
    keys: set[str] = set()

    def add_list(items: list[Any]) -> None:
        keys.add(str(len(items)))
        if items and all(isinstance(x, dict) for x in items):
            for field in set().union(*(x.keys() for x in items)):
                vals = [x.get(field) for x in items]
                if all(_number(v) for v in vals):
                    total = sum(Decimal(str(v)) for v in vals)
                    keys.update(_number_keys(str(total.normalize()) if total % 1 else str(int(total))))

    for source in sources:
        if isinstance(source, BaseModel):
            source = source.model_dump(mode="json")
        if isinstance(source, (list, tuple, set)):
            add_list(list(source))
        elif isinstance(source, dict):
            for v in source.values():
                if isinstance(v, (list, tuple, set)):
                    add_list(list(v))
    return keys


def unsourced_claims(answer: str, sources: Iterable[Any]) -> list[Claim]:
    """Các mảnh số / ngày / giờ / ID trong `answer` không tìm thấy trong `sources`."""
    sources = list(sources)
    known = source_keys(sources) | derived_keys(sources)
    return [c for c in extract_claims(answer) if not c.keys & known]
