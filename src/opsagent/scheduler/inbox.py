"""Hộp thư báo cáo trên web và hàm gửi tin ghép nhiều kênh cho `ReportWorkflow` (UC-06).

Báo cáo luôn được ghi vào hộp thư của người nhận (`report_inbox` trong `scheduler.db`), nên người dùng web đọc
được ngay cả khi chưa cấu hình Telegram. Kênh Telegram (nếu có) gửi thêm theo kiểu cố gắng hết sức: lỗi kênh này
không làm hỏng lần gửi đã vào hộp thư. Khoá chống gửi trùng vẫn nằm ở `RunStore`, không ở đây.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path

from opsagent.core.schemas import Identity
from opsagent.scheduler import cron as cronlib
from opsagent.scheduler.channel import ChatSender, SendError

log = logging.getLogger("opsagent.scheduler.inbox")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS report_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_report_inbox_user ON report_inbox(user_id, id);
"""


class ReportInbox:
    def __init__(self, db_path: Path | str, clock: Callable[[], datetime] | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now(cronlib.TZ))
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def add(self, user_id: str, text: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO report_inbox(user_id, text, created_at) VALUES (?, ?, ?)",
                (user_id, text, self.clock().isoformat()),
            )

    def list(self, user_id: str, limit: int = 20) -> list[dict]:
        """Báo cáo gần nhất của đúng người này; không bao giờ trả tin của người khác."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, text, created_at FROM report_inbox WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, max(1, min(limit, 100))),
            ).fetchall()
        return [dict(r) for r in rows]


def build_report_sender(inbox: ReportInbox, telegram: ChatSender | None = None) -> ChatSender:
    """Ghi vào hộp thư rồi gửi Telegram (nếu có). Chỉ lỗi ghi hộp thư mới làm lần gửi thất bại."""

    def send(owner: Identity, user_id: str, text: str) -> None:
        try:
            inbox.add(user_id, text)
        except sqlite3.Error as exc:
            raise SendError(f"không ghi được hộp thư báo cáo ({type(exc).__name__})", retryable=True) from exc
        if telegram is not None:
            try:
                telegram(owner, user_id, text)
            except SendError as exc:
                log.warning("Telegram chưa gửi được cho %s (đã có trong hộp thư web): %s", user_id, exc)

    return send
