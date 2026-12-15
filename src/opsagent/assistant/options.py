"""Gợi ý lựa chọn thật (nhà cung cấp, mặt hàng, chi nhánh) cho nhánh `ask_user` của router."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from opsagent.core.schemas import Identity
from opsagent.policy.engine import check as policy_check_resource
from opsagent.policy.engine import resolve_branch_scope


def make_option_lookup(db_dir: Path) -> Callable[[str, Identity], list[str]]:
    """Tra cứu chỉ đọc 3–5 lựa chọn thật cho `ask_user` (`supplier`, `sku`, `branch`, UC-01 §5)."""

    def lookup(key: str, identity: Identity) -> list[str]:
        if key == "supplier":
            if not policy_check_resource(identity, "finance.supplier", "read").allowed:
                return []
            ledger_db = db_dir / "ledger.db"
            if not ledger_db.is_file():
                return []
            with closing(sqlite3.connect(f"{ledger_db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
                rows = conn.execute("SELECT name, tax_code FROM suppliers ORDER BY tax_code LIMIT 5").fetchall()
            return [f"{r[0]} ({r[1]})" for r in rows]

        inv_db = db_dir / "inventory.db"
        if not inv_db.is_file():
            return []
        if key == "sku":
            with closing(sqlite3.connect(f"{inv_db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
                rows = conn.execute("SELECT sku, name FROM items ORDER BY sku LIMIT 5").fetchall()
            return [f"{r[0]} ({r[1]})" for r in rows]
        if key == "branch":
            allowed, scoped, _ = resolve_branch_scope(identity, None)
            if not allowed:
                return []
            if scoped:
                return [scoped]
            with closing(sqlite3.connect(f"{inv_db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
                rows = conn.execute("SELECT branch_id, name FROM branches ORDER BY branch_id LIMIT 5").fetchall()
            return [f"{r[0]} ({r[1]})" for r in rows]
        return []

    return lookup
