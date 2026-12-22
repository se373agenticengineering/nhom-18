"""Tra mã số thuế nhà cung cấp từ tên người dùng gõ.

Orchestrator chép nguyên tên trong câu hỏi vào `supplier_id`, còn sổ cái tra theo mã số thuế, nên phòng kế toán phải
đổi tên sang mã. Chỉ nhận khi khớp đúng một nhà cung cấp; khớp nhiều hoặc không khớp thì để người dùng chọn lại.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from opsagent.rag.bm25 import strip_accents

# Từ chỉ loại hình, người dùng hay thêm hoặc bỏ; không dùng để phân biệt nhà cung cấp
_GENERIC = frozenset("cong ty co phan tnhh cp ctcp hop tac xa htx nha cung cap ncc ben".split())


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", strip_accents(str(text)).lower())) - _GENERIC


def match_suppliers(raw: str, suppliers: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Các `(mã số thuế, tên)` khớp `raw`: đúng mã, hoặc mọi từ phân biệt trong `raw` đều có trong tên."""
    rows = [(str(code), str(name)) for code, name in suppliers]
    text = str(raw or "").strip()
    exact = [r for r in rows if r[0] == text]
    wanted = _tokens(text)
    if exact or not wanted:
        return exact
    return [r for r in rows if wanted <= _tokens(r[1])]


def find_suppliers(db_dir: Path | str, raw: str) -> list[tuple[str, str]]:
    db = Path(db_dir) / "ledger.db"
    if not db.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            return match_suppliers(raw, conn.execute("SELECT tax_code, name FROM suppliers ORDER BY tax_code"))
    except sqlite3.Error:
        return []


def resolve_supplier_id(db_dir: Path | str, raw: str) -> str:
    """Mã số thuế khi khớp duy nhất; không thì trả nguyên `raw` để tool phía sau báo không tìm thấy."""
    found = find_suppliers(db_dir, raw)
    return found[0][0] if len(found) == 1 else str(raw or "").strip()
