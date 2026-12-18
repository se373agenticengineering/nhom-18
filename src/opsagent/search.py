"""Tìm kiếm chung cho bảng lệnh Ctrl+K: nhân viên, khách hàng, mặt hàng, phiếu, case CSKH.

Nguyên tắc:
- Mỗi nhóm chỉ trả khi người gọi qua kiểm quyền tầng 1 (`PolicyEngine.check`, không ghi audit) hoặc qua
  service hiện có (phiếu qua `WorkRequests`, nhân viên qua danh bạ có kiểm quyền). Nhóm không có quyền
  bị bỏ khỏi kết quả như thể không tồn tại: không báo "bị chặn", không trả nhóm rỗng.
- So khớp bằng Python trên chuỗi đã bỏ dấu và hạ chữ hoa, không dùng `LIKE`, nên `%` và `_` trong câu tìm
  chỉ là ký tự thường. Quy mô dữ liệu demo nhỏ; mỗi nhóm đọc tối đa `SCAN_LIMIT` dòng.
- Không đi qua `ActionExecutor`: nó ghi một dòng audit cho mỗi lần gọi (kiểm tầng 1 có audit), tức là nhiều dòng
  cho mỗi lần gõ phím. Tìm kiếm là đọc, nên không ghi audit từng lần; dữ liệu trả về chỉ gồm trường định danh
  mà các trang danh sách tương ứng đã hiện cho đúng vai trò đó.
"""

from __future__ import annotations

import logging
import sqlite3
import unicodedata
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from opsagent.core.schemas import Identity
from opsagent.policy.engine import get_engine
from opsagent.work_requests import ROLE_LABELS, WorkRequests

log = logging.getLogger(__name__)

PER_GROUP = 5
MIN_CHARS = 2
SCAN_LIMIT = 5000


def fold(text: Any) -> str:
    """Bỏ dấu tiếng Việt (kể cả đ/Đ), hạ chữ hoa, gộp khoảng trắng."""
    s = unicodedata.normalize("NFD", str(text or "").replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.casefold().split())


class Search:
    def __init__(
        self,
        db_dir: Path | str,
        *,
        employees: Callable[[dict], list[dict]] | None = None,
        approvals: Any = None,
        cs_cases: Callable[[], list[Any]] | None = None,
    ) -> None:
        self.db_dir = Path(db_dir)
        self._employees = employees
        self._approvals = approvals
        self._cs_cases = cs_cases

    @staticmethod
    def _allowed(ident: Identity, resource: str) -> bool:
        return get_engine().check(ident, resource, "read").allowed

    def _rows(self, db: str, sql: str) -> list[sqlite3.Row]:
        path = self.db_dir / db
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql + f" LIMIT {SCAN_LIMIT}").fetchall()

    @staticmethod
    def _pick(rows, q, fields, make):
        out = []
        for r in rows:
            if any(q in fold(r[f]) for f in fields):
                out.append(make(r))
                if len(out) >= PER_GROUP:
                    break
        return out

    def _employees_group(self, current: dict, q: str):
        if self._employees is None:
            return []
        try:
            rows = self._employees(current)
        except Exception:  # noqa: BLE001 - không có quyền quản lý nhân viên: nhóm biến mất
            return []
        rows = [{k: r.get(k) or "" for k in ("employee_id", "name", "role", "branch", "department")} for r in rows]
        return self._pick(
            rows,
            q,
            ("name", "employee_id"),
            lambda r: {
                "title": r["name"],
                "sub": f"{ROLE_LABELS.get(r['role'], r['role'])} · {r['branch']} · {r['employee_id']}",
                "href": "/hr",
            },
        )

    def _customers_group(self, ident: Identity, q: str):
        if not self._allowed(ident, "sales.crm"):
            return []
        rows = self._rows("crm.db", "SELECT customer_id, name, phone, email, tier FROM customers ORDER BY customer_id")
        return self._pick(
            rows,
            q,
            ("name", "phone", "email", "customer_id"),
            lambda r: {"title": r["name"], "sub": f"{r['customer_id']} · {r['tier']}", "href": "/sales"},
        )

    def _items_group(self, ident: Identity, q: str):
        if not self._allowed(ident, "ops.inventory"):
            return []
        rows = self._rows("inventory.db", "SELECT sku, name, unit FROM items ORDER BY sku")
        return self._pick(
            rows,
            q,
            ("name", "sku"),
            lambda r: {"title": r["name"], "sub": f"{r['sku']} · {r['unit']}", "href": "/inventory"},
        )

    def _requests_group(self, ident: Identity, q: str):
        rows = WorkRequests(self.db_dir, approvals=self._approvals).list(ident, "all")
        return self._pick(
            [{"title": r["title"], "kind": r["kind_label"], "id": r["id"], "r": r} for r in rows],
            q,
            ("title", "kind", "id"),
            lambda r: {
                "title": r["title"],
                "sub": f"{r['kind']} · {r['r']['status_label']}",
                "href": "/requests" if r["r"]["mine"] else r["r"]["href"],
            },
        )

    def _cases_group(self, ident: Identity, q: str):
        if not self._allowed(ident, "cs.case"):
            return []
        if self._cs_cases is not None:
            cases = self._cs_cases()
        else:
            path = self.db_dir / "uc11" / "cs.db"
            if not path.is_file():
                return []
            from opsagent.cs.state import CSCaseStore

            cases = CSCaseStore(path).list_cases(limit=200)
        rows = [
            {"case_id": c.case_id, "who": (c.customer or {}).get("name", ""), "category": str(c.category)}
            for c in cases
        ]
        return self._pick(
            rows,
            q,
            ("case_id", "who", "category"),
            lambda r: {"title": r["who"] or r["case_id"], "sub": f"{r['case_id']} · {r['category']}", "href": "/cs"},
        )

    def search(self, ident: Identity, current: dict, query: str) -> list[dict[str, Any]]:
        q = fold(query)
        if len(q) < MIN_CHARS:
            return []
        groups = []
        for key, label, run in (
            ("employees", "Nhân viên", lambda: self._employees_group(current, q)),
            ("customers", "Khách hàng", lambda: self._customers_group(ident, q)),
            ("items", "Mặt hàng", lambda: self._items_group(ident, q)),
            ("requests", "Phiếu", lambda: self._requests_group(ident, q)),
            ("cases", "Case CSKH", lambda: self._cases_group(ident, q)),
        ):
            try:
                items = run()
            except Exception:  # noqa: BLE001 - một nhóm lỗi không làm mất các nhóm khác
                log.exception("Nhóm tìm kiếm %s lỗi; bỏ qua", key)
                continue
            if items:  # nhóm rỗng không trả, để không lộ nhóm nào bị ẩn
                groups.append({"key": key, "label": label, "items": items})
        return groups
