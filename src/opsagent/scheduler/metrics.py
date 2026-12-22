"""Lấy 5 nhóm số liệu cho báo cáo định kỳ (spec UC-06 §3, node `collect_metric`).

Đọc các SQLite do `scripts/seed.py` dựng (`crm.db`, `inventory.db`, `hr.db`, `ledger.db`), **chỉ đọc** (mở `mode=ro`),
bằng hàm riêng của UC-06. Đây là cầu nối tới khi contracts §6 có hai tool đọc mới (`hr_mcp.list_approved_leave`,
`ledger_mcp.list_payables_due`): khi đó phần truy vấn chuyển vào MCP server, còn cửa sổ dữ liệu và quyền giữ ở đây.

Cửa sổ dữ liệu tính từ **thời điểm lịch**, không từ lúc chạy, để chạy lại hay chạy bù vẫn ra cùng số:
- doanh thu, món bán chạy: kỳ vừa kết thúc (tuần ISO trước với job tuần, tháng trước với job tháng, ngày trước còn lại);
- tồn kho thấp: ảnh chụp lúc chạy; nghỉ phép đã duyệt và hoá đơn đến hạn: 7 ngày từ ngày của lịch (gồm cả ngày đó).

Mỗi `MetricSection` mang `source_query` ({db, sql, params}) để validator đối chiếu chạy lại bằng đường mã riêng.
Chủ job không có quyền đọc nhóm nào thì nhóm đó là `denied` ngay, không truy vấn. Người có vai trò trong
`branch_scoped_roles` chỉ thấy số liệu chi nhánh của mình.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from opsagent.core.schemas import ErrorCode, ErrorInfo, Identity, MetricType
from opsagent.scheduler import cron as cronlib
from opsagent.scheduler.schemas import MetricSection

ROOT = Path(__file__).resolve().parents[3]
POLICY_PATH = ROOT / "config" / "policy.yaml"

SOURCES: dict[MetricType, tuple[str, str]] = {  # nhóm → (hệ thống nguồn, file SQLite)
    "revenue_by_branch": ("crm", "crm.db"),
    "top_items": ("crm", "crm.db"),
    "stock_below_min": ("inventory", "inventory.db"),
    "staff_on_leave": ("hr", "hr.db"),
    "payables_due": ("ledger", "ledger.db"),
}
TOP_ITEMS = 5
PAYMENT_TERM_DAYS = 15  # QT-FIN-02 §3.1: hạn = ngày nhận đủ chứng từ + 15 ngày
LOOKAHEAD_DAYS = 7


class SourceError(Exception):
    """Nguồn số liệu lỗi. `retryable` nói client có nên thử lại (contracts §6)."""

    def __init__(self, message: str, code: ErrorCode = "tool_error", retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable

    def info(self) -> ErrorInfo:
        return ErrorInfo(code=self.code, message=str(self), retryable=self.retryable)


@dataclass(frozen=True)
class Window:
    date_from: date
    date_to: date  # gồm cả ngày này

    def as_dict(self) -> dict[str, str]:
        return {"from": self.date_from.isoformat(), "to": self.date_to.isoformat()}


def report_window(unit: str, scheduled_for: datetime) -> Window:
    """Kỳ vừa kết thúc so với thời điểm lịch."""
    today = scheduled_for.astimezone(cronlib.TZ).date()
    if unit == "week":
        end = today - timedelta(days=today.weekday() + 1)  # Chủ nhật tuần trước
        return Window(end - timedelta(days=6), end)
    if unit == "month":
        end = today.replace(day=1) - timedelta(days=1)
        return Window(end.replace(day=1), end)
    yesterday = today - timedelta(days=1)
    return Window(yesterday, yesterday)


def forward_window(scheduled_for: datetime) -> Window:
    today = scheduled_for.astimezone(cronlib.TZ).date()
    return Window(today, today + timedelta(days=LOOKAHEAD_DAYS - 1))


@dataclass(frozen=True)
class ReportAccess:
    """Ai được đưa nhóm số liệu nào vào báo cáo; đọc từ `report_metrics` & `scope_rules` của config/policy.yaml."""

    metrics: dict[str, dict[str, Any]]
    branch_scoped_roles: frozenset[str]
    central_branches: frozenset[str] = frozenset({"hq", "kho_go_vap"})

    @classmethod
    def load(cls, path: Path | str = POLICY_PATH) -> ReportAccess:
        p = Path(path)
        data = (yaml.safe_load(p.read_text(encoding="utf-8-sig")) if p.exists() else None) or {}
        section = data.get("report_metrics") or {}
        scope_cfg = data.get("scope_rules") or {}
        scoped_roles = scope_cfg.get("branch_scoped_roles")
        if scoped_roles is None:
            scoped_roles = section.get("branch_scoped_roles") or []
        central = scope_cfg.get("central_branches")
        central_set = frozenset(central) if central is not None else frozenset({"hq", "kho_go_vap"})
        return cls(section.get("metrics") or {}, frozenset(scoped_roles), central_set)

    def can_read(self, metric: str, owner: Identity) -> bool:
        rule = self.metrics.get(metric) or {}
        if owner.role in (rule.get("roles") or []):
            return True
        return owner.role in ((rule.get("dept_roles") or {}).get(owner.department) or [])

    def branch_filter(self, owner: Identity) -> str | None:
        if owner.role in self.branch_scoped_roles and owner.branch not in self.central_branches:
            return owner.branch
        return None


def _rows(db: Path, sql: str, params: list[Any]) -> list[tuple]:
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        locked = "locked" in str(exc) or "busy" in str(exc)
        raise SourceError(f"{db.name}: {exc}", "tool_timeout" if locked else "tool_error", retryable=locked) from exc
    except sqlite3.Error as exc:
        raise SourceError(f"{db.name}: {exc}") from exc


def _query(db_name: str, sql: str, params: list[Any]) -> str:
    return json.dumps({"db": db_name, "sql": sql, "params": params}, ensure_ascii=False)


class SqliteSources:
    """Bốn hệ thống giả lập đọc từ `db_dir` (mặc định `$DB_DIR` hoặc `var/`)."""

    def __init__(self, db_dir: Path | str | None = None, access: ReportAccess | None = None):
        self.db_dir = Path(db_dir or os.getenv("DB_DIR", ROOT / "var"))
        self.access = access or ReportAccess.load()

    def collect(self, metric: MetricType, owner: Identity, scheduled_for: datetime, unit: str) -> MetricSection:
        """Một nhóm số liệu, chạy với quyền của `owner`. Lỗi nguồn ném `SourceError` để bên gọi quyết retry."""
        as_of = scheduled_for.astimezone(cronlib.TZ).date().isoformat()
        if not self.access.can_read(metric, owner):
            # không truy vấn, không dùng quyền cao hơn, và không bỏ qua im lặng: báo cáo ghi rõ "không có quyền xem"
            error = ErrorInfo(code="policy_denied", message="không có quyền xem", retryable=False)
            return MetricSection(metric=metric, status="denied", error=error, as_of=as_of)
        branch = self.access.branch_filter(owner)
        build = getattr(self, f"_{metric}")
        data, source_query = build(branch, unit, scheduled_for)
        return MetricSection(metric=metric, status="ok", data=data, source_query=source_query, as_of=as_of)

    def _db(self, metric: MetricType) -> tuple[Path, str]:
        name = SOURCES[metric][1]
        return self.db_dir / name, name

    def _revenue_by_branch(self, branch, unit, scheduled_for):
        window = report_window(unit, scheduled_for)
        sql = "SELECT branch, COUNT(*), SUM(total_amount) FROM orders WHERE order_date BETWEEN ? AND ?"
        params: list[Any] = [window.date_from.isoformat(), window.date_to.isoformat()]
        if branch:
            sql, params = sql + " AND branch = ?", [*params, branch]
        sql += " GROUP BY branch ORDER BY branch"
        db, name = self._db("revenue_by_branch")
        rows = [{"branch": b, "orders": int(n), "revenue": int(total)} for b, n, total in _rows(db, sql, params)]
        data = {
            "window": window.as_dict(),
            "branches": rows,
            "total_orders": sum(r["orders"] for r in rows),
            "total_revenue": sum(r["revenue"] for r in rows),
        }
        return data, _query(name, sql, params)

    def _top_items(self, branch, unit, scheduled_for):
        window = report_window(unit, scheduled_for)
        sql = "SELECT items_json FROM orders WHERE order_date BETWEEN ? AND ?"
        params: list[Any] = [window.date_from.isoformat(), window.date_to.isoformat()]
        if branch:
            sql, params = sql + " AND branch = ?", [*params, branch]
        sql += " ORDER BY order_id"
        db, name = self._db("top_items")
        totals: dict[str, list[int]] = {}
        for (items_json,) in _rows(db, sql, params):
            try:
                lines = json.loads(items_json)
                for line in lines:
                    acc = totals.setdefault(line["item"], [0, 0])
                    acc[0] += int(line["qty"])
                    acc[1] += int(line["qty"]) * int(line["price"])
            except (ValueError, KeyError, TypeError) as exc:
                raise SourceError(f"{name}: items_json không đọc được") from exc
        ranked = sorted(totals.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))[:TOP_ITEMS]
        data = {"window": window.as_dict(), "items": [{"item": k, "qty": v[0], "revenue": v[1]} for k, v in ranked]}
        return data, _query(name, sql, params)

    def _stock_below_min(self, branch, unit, scheduled_for):
        sql = (
            "SELECT s.sku, i.name, s.branch, s.quantity, i.min_stock_level FROM stocks s "
            "JOIN items i ON i.sku = s.sku WHERE s.quantity < i.min_stock_level"
        )
        params: list[Any] = []
        if branch:
            sql, params = sql + " AND s.branch = ?", [branch]
        sql += " ORDER BY s.branch, s.sku"
        db, name = self._db("stock_below_min")
        items = [
            {"sku": sku, "name": n, "branch": b, "quantity": int(q), "min": int(m)}
            for sku, n, b, q, m in _rows(db, sql, params)
        ]
        return {"items": items}, _query(name, sql, params)

    def _staff_on_leave(self, branch, unit, scheduled_for):
        window = forward_window(scheduled_for)
        sql = (
            "SELECT l.request_id, l.employee_id, e.name, e.branch, l.date_from, l.date_to FROM leave_requests l "
            "JOIN employees e ON e.employee_id = l.employee_id "
            "WHERE l.status = 'approved' AND l.date_to >= ? AND l.date_from <= ?"
        )
        params: list[Any] = [window.date_from.isoformat(), window.date_to.isoformat()]
        if branch:
            sql, params = sql + " AND e.branch = ?", [*params, branch]
        sql += " ORDER BY l.date_from, l.employee_id"
        db, name = self._db("staff_on_leave")
        # chỉ tên và ngày; lý do nghỉ không nằm trong truy vấn
        leaves = [
            {"employee_id": eid, "name": n, "branch": b, "date_from": f, "date_to": t}
            for _rid, eid, n, b, f, t in _rows(db, sql, params)
        ]
        return {"window": window.as_dict(), "leaves": leaves}, _query(name, sql, params)

    def _payables_due(self, branch, unit, scheduled_for):
        return self._payables(forward_window(scheduled_for))

    def payables(self, owner: Identity, now: datetime, *, date_to: date | None = None, supplier: str | None = None):
        """Công nợ theo câu hỏi: tới `date_to` (mặc định 7 ngày), hoặc mọi khoản của một nhà cung cấp (theo MST)."""
        as_of = now.astimezone(cronlib.TZ).date()
        if not self.access.can_read("payables_due", owner):
            error = ErrorInfo(code="policy_denied", message="không có quyền xem", retryable=False)
            return MetricSection(metric="payables_due", status="denied", error=error, as_of=as_of.isoformat())
        window = Window(date.min, date.max) if supplier else forward_window(now)
        if not supplier and date_to and date_to >= as_of:
            window = Window(as_of, date_to)
        data, query = self._payables(window, supplier)
        if supplier:
            data["window"] = None  # mọi khoản chưa trả, không giới hạn ngày
        return MetricSection(metric="payables_due", status="ok", data=data, source_query=query, as_of=as_of.isoformat())

    def _payables(self, window: Window, supplier: str | None = None):
        # Hạn = max(ngày hoá đơn, ngày phiếu nhập) + 15 ngày: seed chưa có "ngày nhận đủ chứng từ" nên là số xấp xỉ.
        # Seed không có lệnh chi hoàn tất (payment_requests chỉ ở pending_approval) nên mọi hoá đơn đều chưa thanh toán.
        sql = (
            "SELECT i.invoice_no, s.name, i.total_amount, "
            f"date(max(i.invoice_date, COALESCE((SELECT MAX(r.receipt_date) FROM receipts r WHERE r.po_no = i.po_no), "
            f"i.invoice_date)), '+{PAYMENT_TERM_DAYS} days') AS due_date "
            "FROM invoices i JOIN suppliers s ON s.tax_code = i.supplier_tax_code "
            "WHERE due_date BETWEEN ? AND ? "
            + ("AND i.supplier_tax_code = ? " if supplier else "")
            + "ORDER BY due_date, i.invoice_no"
        )
        params = [window.date_from.isoformat(), window.date_to.isoformat(), *([supplier] if supplier else [])]
        db, name = self._db("payables_due")
        invoices = [
            {"invoice_no": no, "supplier": supplier, "amount": int(amount), "due_date": due}
            for no, supplier, amount, due in _rows(db, sql, params)
        ]
        data = {
            "window": window.as_dict(),
            "approximate": True,
            "invoices": invoices,
            "total_amount": sum(i["amount"] for i in invoices),
        }
        return data, _query(name, sql, params)
