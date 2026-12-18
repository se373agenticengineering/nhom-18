"""Trung tâm thông báo: suy ra khi đọc từ dữ liệu sẵn có, chỉ lưu thêm trạng thái "đã đọc".

Không module nghiệp vụ nào phải ghi thông báo. Mỗi nguồn đi qua service hiện có
(`ApprovalService`, `StockTransfers`, kho case CSKH, `ReportInbox`) nên quyền xem được thừa hưởng nguyên vẹn.
Một nguồn lỗi thì bỏ qua nguồn đó và ghi log; các nguồn còn lại vẫn trả bình thường.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from opsagent.core.schemas import VN_TZ, Identity, now_vn

log = logging.getLogger(__name__)

WINDOW = timedelta(days=14)
MAX_ITEMS = 50
CS_SOON = timedelta(hours=2)
# Cùng tập trạng thái chờ duyệt mà giao diện (`web/app.js`) đang dùng.
PENDING = frozenset({"pending", "pending_approval", "waiting_approval"})
CS_OPEN_CLOSED = frozenset({"resolved", "closed_spam"})
BRANCHES = {
    "q1": "Quán Quận 1",
    "q3": "Quán Quận 3",
    "binh_thanh": "Quán Bình Thạnh",
    "phu_nhuan": "Quán Phú Nhuận",
    "thu_duc": "Quán Thủ Đức",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notification_reads (
    user_id TEXT NOT NULL,
    notification_id TEXT NOT NULL,
    read_at TEXT NOT NULL,
    PRIMARY KEY (user_id, notification_id)
);
"""


def _parse(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value.replace(tzinfo=VN_TZ) if value.tzinfo is None else value.astimezone(VN_TZ)


def _item(nid: str, title: str, body: str, href: str, at: datetime) -> dict[str, Any]:
    return {"id": nid, "title": title, "body": body, "href": href, "created_at": at.isoformat()}


class NotificationFeed:
    """`list(identity)` trả thông báo của đúng người đó; `mark_read` chỉ ghi dấu đã đọc.

    Các nguồn là hàm gọi lại để test thay thế được; mặc định dựng từ `db_dir`.
    """

    def __init__(
        self,
        db_dir: Path | str,
        *,
        approvals: Any = None,
        transfers: Any = None,
        cs_cases: Callable[[], list[Any]] | None = None,
        reports: Callable[[str], list[dict]] | None = None,
        cs_allowed: Callable[[Identity], bool] | None = None,
        clock: Callable[[], datetime] = now_vn,
    ) -> None:
        self.db_dir = Path(db_dir)
        self.db_path = self.db_dir / "notifications.db"
        self._approvals = approvals
        self._transfers = transfers
        self._cs_cases = cs_cases
        self._reports = reports
        self._cs_allowed = cs_allowed
        self.clock = clock
        self.db_dir.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    # ------------------------------------------------------------------ nguồn
    def _from_approvals(self, ident: Identity, now: datetime) -> list[dict]:
        service = self._approvals
        if service is None:
            from opsagent.api.approvals import ApprovalService

            service = ApprovalService(approvals_db=self.db_dir / "approvals.db")
        out = []
        # status=None: lấy cả phiếu đã quyết định; mặc định của list_approvals chỉ trả phiếu chờ duyệt.
        for a in service.list_approvals(ident, status=None):
            aid, status = a.get("approval_id"), a.get("status")
            title = str(a.get("title") or a.get("kind") or aid)
            if status in PENDING and a.get("approver_user_id") == ident.user_id:
                at = _parse(a.get("created_at"))
                if at:
                    out.append(_item(f"approval:{aid}:pending", "Có phiếu cần bạn duyệt", title, "/approvals", at))
            elif status in {"approved", "rejected"} and a.get("requested_by") == ident.user_id:
                at = _parse(a.get("decided_at")) or _parse(a.get("created_at"))
                if at:
                    head = "Phiếu của bạn đã được duyệt" if status == "approved" else "Phiếu của bạn bị từ chối"
                    out.append(_item(f"approval:{aid}:{status}", head, title, "/approvals", at))
        return out

    def _from_transfers(self, ident: Identity, now: datetime) -> list[dict]:
        from opsagent.stock_transfers import StockTransfers, TransferError

        service = self._transfers or StockTransfers(self.db_dir)
        try:
            rows = service.list(ident)
        except TransferError as exc:
            if exc.code == "policy_denied":  # vai trò không có chuyến giao: không phải lỗi
                return []
            raise
        out = []
        for t in rows:
            what = f"{t.get('sku')} · {t.get('quantity')}"
            shop = BRANCHES.get(t.get("branch"), str(t.get("branch")))
            if ident.role == "driver" and t.get("status") == "handed_over" and t.get("driver_user_id") == ident.user_id:
                at = _parse(t.get("handed_over_at"))
                if at:
                    nid = f"transfer:{t['request_id']}:assigned:{t.get('assignment_id')}"
                    out.append(_item(nid, "Bạn được giao một chuyến", f"{what}: Kho Gò Vấp → {shop}", "/transfers", at))
            elif (
                t.get("status") == "delivered"
                and ident.role == "manager"
                and ident.department == "ops"
                and ident.branch == t.get("branch")
            ):
                at = _parse(t.get("delivered_at"))
                if at:
                    out.append(
                        _item(
                            f"transfer:{t['request_id']}:delivered",
                            "Hàng đã tới, chờ quán nhận",
                            f"{what} từ Kho Gò Vấp",
                            "/transfers",
                            at,
                        )
                    )
        return out

    def _from_cs(self, ident: Identity, now: datetime) -> list[dict]:
        if self._cs_allowed is not None:
            allowed = self._cs_allowed(ident)
        else:
            from opsagent.policy.engine import get_engine

            allowed = get_engine().check(ident, "cs.case", "read").allowed
        if not allowed:
            return []
        cases = self._cs_cases() if self._cs_cases is not None else self._default_cs_cases()
        out = []
        for c in cases:
            if getattr(c, "status", "") in CS_OPEN_CLOSED:
                continue
            deadline = _parse(getattr(c, "response_deadline", None))
            if deadline is None or now < deadline - CS_SOON:
                continue
            who = (getattr(c, "customer", None) or {}).get("name") or c.case_id
            if now >= deadline:
                out.append(_item(f"cs:{c.case_id}:overdue", "Case CSKH đã quá hạn", str(who), "/cs", deadline))
            else:
                left = max(1, int((deadline - now).total_seconds() // 60))
                out.append(
                    _item(
                        f"cs:{c.case_id}:due_soon",
                        "Case CSKH sắp quá hạn",
                        f"{who} · còn {left} phút",
                        "/cs",
                        deadline - CS_SOON,
                    )
                )
        return out

    def _default_cs_cases(self) -> list[Any]:
        path = self.db_dir / "uc11" / "cs.db"
        if not path.is_file():
            return []
        from opsagent.cs.state import CSCaseStore

        return CSCaseStore(path).list_cases(limit=200)

    def _from_reports(self, ident: Identity, now: datetime) -> list[dict]:
        if self._reports is None:
            return []
        out = []
        for r in self._reports(ident.user_id):
            at = _parse(r.get("created_at"))
            if at:
                text = " ".join(str(r.get("text", "")).split())
                out.append(_item(f"report:{r['id']}", "Báo cáo mới", text[:140], "/jobs", at))
        return out

    # ------------------------------------------------------------------ API
    def _collect(self, ident: Identity) -> list[dict[str, Any]]:
        now = self.clock()
        items: list[dict[str, Any]] = []
        for name, source in (
            ("approvals", self._from_approvals),
            ("transfers", self._from_transfers),
            ("cs", self._from_cs),
            ("reports", self._from_reports),
        ):
            try:
                items.extend(source(ident, now))
            except Exception:  # noqa: BLE001 - một nguồn lỗi không được làm hỏng cả danh sách
                log.exception("Nguồn thông báo %s lỗi; bỏ qua", name)
        cutoff = now - WINDOW
        fresh = [i for i in items if _parse(i["created_at"]) >= cutoff]
        fresh.sort(key=lambda i: (i["created_at"], i["id"]), reverse=True)
        return fresh[:MAX_ITEMS]

    def list(self, ident: Identity) -> list[dict[str, Any]]:
        items = self._collect(ident)
        with closing(self._connect()) as conn:
            read = {
                r[0]
                for r in conn.execute(
                    "SELECT notification_id FROM notification_reads WHERE user_id=?", (ident.user_id,)
                )
            }
        return [{**i, "read": i["id"] in read} for i in items]

    def mark_read(self, ident: Identity, ids: list[str] | None = None, *, all_: bool = False) -> int:
        """Đánh dấu đã đọc. Chỉ nhận id đang có trong danh sách của chính người này."""
        current = {i["id"] for i in self._collect(ident)}
        targets = current if all_ else current & set(ids or [])
        now = self.clock().isoformat()
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT OR IGNORE INTO notification_reads (user_id, notification_id, read_at) VALUES (?,?,?)",
                [(ident.user_id, nid, now) for nid in sorted(targets)],
            )
            # Dấu đã đọc của thông báo ngoài cửa sổ 14 ngày không còn ý nghĩa.
            conn.execute("DELETE FROM notification_reads WHERE read_at < ?", ((self.clock() - 2 * WINDOW).isoformat(),))
        return len(targets)
