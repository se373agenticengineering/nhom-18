"""Lưu trữ phiên hội thoại `/assistant` và quản lý cửa sổ ngữ cảnh (context window + compaction).

Mỗi phiên (`thread_id`) gắn chặt với đúng một `user_id` phía server:
- Lưu toàn bộ các lượt hỏi–đáp (`chat_turns`) để người dùng mở lại lịch sử trên giao diện `/assistant`.
- Giữ cửa sổ ngữ cảnh giới hạn cho LLM (`DEFAULT_WINDOW_TURNS` lượt gần nhất nguyên vẹn + bản tóm tắt
  cuốn chiếu `summary` cho các lượt cũ hơn) nhằm giữ ngữ cảnh nối tiếp mà không phình token.
- Hỗ trợ SQLite cục bộ (`var/chat_threads.db`) và Neon PostgreSQL khi bật `OPSAGENT_USE_CLOUD_DB=1`.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from opsagent.core.checkpointer import resolve_postgres_url
from opsagent.core.schemas import now_vn
from opsagent.core.trace import REDACTED, redact

DEFAULT_WINDOW_TURNS = 6
DEFAULT_MAX_TURN_CHARS = 420
DEFAULT_MAX_CONTEXT_CHARS = 3200
DEFAULT_MAX_SUMMARY_CHARS = 900
DEFAULT_RETENTION_DAYS = 30

_SECRET_KV_RE = re.compile(
    r"(?i)\b(password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret)\b(\s*[:=]\s*)([^\s,;\"']+)"
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-]{8,}")
_DSN_PASS_RE = re.compile(r"(?i)\b((?:postgres(?:ql)?|mysql(?:\+\w+)?|redis|https?)://[^:@\s/]+:)([^@\s/]+)(@)")


def redact_text(text: str) -> str:
    """Che thông tin xác thực/bí mật dạng văn bản (password, token, api_key, Bearer, mật khẩu DSN) trước khi lưu."""
    out = str(text or "")
    out = _DSN_PASS_RE.sub(rf"\1{REDACTED}\3", out)
    out = _BEARER_RE.sub(rf"\1{REDACTED}", out)
    out = _SECRET_KV_RE.sub(rf"\1\2{REDACTED}", out)
    return out


def _clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(limit - 1, 0)].rstrip() + "…"


def _make_title(first_message: str) -> str:
    line = next((ln.strip() for ln in str(first_message or "").splitlines() if ln.strip()), "")
    return _clip(line or "Cuộc trò chuyện mới", 72)


def _compact_turns_into_summary(existing_summary: str, dropped_turns: list[dict[str, Any]]) -> str:
    """Nén các lượt hỏi–đáp cũ thành bản tóm tắt cuốn chiếu ngắn gọn trong giới hạn `DEFAULT_MAX_SUMMARY_CHARS`."""
    lines = [ln.strip() for ln in existing_summary.splitlines() if ln.strip()]
    for turn in dropped_turns:
        tag = turn.get("intent") or turn.get("route") or "chat"
        u = _clip(str(turn.get("user_message") or ""), 110)
        a = _clip(str(turn.get("assistant_answer") or ""), 130)
        lines.append(f"- [{tag}] {u} -> {a}")
    joined = "\n".join(lines)
    while len(joined) > DEFAULT_MAX_SUMMARY_CHARS and len(lines) > 1:
        lines.pop(0)
        joined = "\n".join(lines)
    if len(joined) > DEFAULT_MAX_SUMMARY_CHARS:
        joined = _clip(joined, DEFAULT_MAX_SUMMARY_CHARS)
    return joined


_SUBMITTING_TTL_SECONDS = 300


def _is_submitting(draft: Any) -> bool:
    """Bản nháp đang gửi. Quá 5 phút (tiến trình chết giữa chừng) thì không còn chặn bản nháp mới."""
    if not isinstance(draft, dict) or draft.get("status") != "submitting":
        return False
    try:
        since = datetime.fromisoformat(str(draft.get("submitting_at")))
        return (now_vn() - since).total_seconds() < _SUBMITTING_TTL_SECONDS
    except (TypeError, ValueError):
        return False


class ChatThreadStore:
    """Kho lưu phiên chat theo `thread_id` và `user_id` trên SQLite hoặc Neon PostgreSQL."""

    def __init__(
        self,
        db_dir: Path | str,
        *,
        postgres_url: str | None = None,
        window_turns: int = DEFAULT_WINDOW_TURNS,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> None:
        self.db_dir = Path(db_dir)
        self.window_turns = max(1, window_turns)
        self.max_context_chars = max(400, max_context_chars)
        self.retention_days = max(1, retention_days)
        self._lock = threading.Lock()
        self._pool: Any = None
        self._sqlite: sqlite3.Connection | None = None

        pg_url = resolve_postgres_url(postgres_url)
        if pg_url:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            self._pool = ConnectionPool(
                pg_url,
                min_size=1,
                max_size=4,
                timeout=5.0,
                max_idle=120.0,
                max_lifetime=240.0,
                check=ConnectionPool.check_connection,
                kwargs={
                    "autocommit": True,
                    "connect_timeout": 5,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                    "keepalives": 1,
                    "keepalives_idle": 30,
                    "keepalives_interval": 10,
                    "keepalives_count": 3,
                },
                open=True,
            )
            self._init_schema()
            return

        self.db_dir.mkdir(parents=True, exist_ok=True)
        self._sqlite = sqlite3.connect(self.db_dir / "chat_threads.db", check_same_thread=False)
        self._sqlite.row_factory = sqlite3.Row
        self._init_schema()

    def _is_pg(self) -> bool:
        return self._pool is not None

    def _sql(self, query: str) -> str:
        return query.replace("?", "%s") if self._is_pg() else query

    def _fetchone(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        sql = self._sql(query)
        if self._pool is not None:
            with self._pool.connection() as conn:
                row = conn.execute(sql, params).fetchone()
                return dict(row) if row is not None else None
        assert self._sqlite is not None
        with self._lock:
            row = self._sqlite.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def _fetchall(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        sql = self._sql(query)
        if self._pool is not None:
            with self._pool.connection() as conn:
                return [dict(r) for r in conn.execute(sql, params).fetchall()]
        assert self._sqlite is not None
        with self._lock:
            return [dict(r) for r in self._sqlite.execute(sql, params).fetchall()]

    def _execute(self, query: str, params: tuple[Any, ...] = ()) -> int:
        sql = self._sql(query)
        if self._pool is not None:
            with self._pool.connection() as conn:
                cur = conn.execute(sql, params)
                return int(cur.rowcount or 0)
        assert self._sqlite is not None
        with self._lock:
            cur = self._sqlite.execute(sql, params)
            self._sqlite.commit()
            return int(cur.rowcount or 0)

    def _init_schema(self) -> None:
        id_col = "BIGSERIAL PRIMARY KEY" if self._is_pg() else "INTEGER PRIMARY KEY AUTOINCREMENT"
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS chat_threads (
                thread_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                compacted_until_id BIGINT NOT NULL DEFAULT 0,
                active_draft_json TEXT NOT NULL DEFAULT '{}',
                active_draft_revision BIGINT NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS chat_turns (
                id {id_col},
                thread_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                user_message TEXT NOT NULL,
                assistant_answer TEXT NOT NULL,
                route TEXT NOT NULL,
                intent TEXT NOT NULL DEFAULT '',
                meta_json TEXT NOT NULL DEFAULT '{{}}',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_chat_threads_user ON chat_threads(user_id, updated_at)",
            "CREATE INDEX IF NOT EXISTS idx_chat_turns_thread ON chat_turns(thread_id, id)",
        ]
        if self._pool is not None:
            with self._pool.connection() as conn:
                for stmt in stmts:
                    conn.execute(stmt)
                conn.execute(
                    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS active_draft_json TEXT NOT NULL DEFAULT '{}' "
                )
                conn.execute(
                    "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS active_draft_revision BIGINT NOT NULL DEFAULT 0"
                )
            return
        assert self._sqlite is not None
        with self._lock:
            for stmt in stmts:
                self._sqlite.execute(stmt)
            columns = {row[1] for row in self._sqlite.execute("PRAGMA table_info(chat_threads)").fetchall()}
            if "active_draft_json" not in columns:
                self._sqlite.execute("ALTER TABLE chat_threads ADD COLUMN active_draft_json TEXT NOT NULL DEFAULT '{}'")
            if "active_draft_revision" not in columns:
                self._sqlite.execute(
                    "ALTER TABLE chat_threads ADD COLUMN active_draft_revision BIGINT NOT NULL DEFAULT 0"
                )
            self._sqlite.commit()

    def get_draft_state(self, user_id: str, thread_id: str) -> dict[str, Any] | None:
        """Đọc trạng thái draft sau khi xác thực chủ sở hữu thread."""
        row = self._fetchone(
            "SELECT active_draft_json, active_draft_revision FROM chat_threads WHERE thread_id = ? AND user_id = ?",
            (thread_id, user_id),
        )
        if row is None:
            return None
        try:
            draft = json.loads(str(row.get("active_draft_json") or "{}"))
        except ValueError:
            draft = {}
        # Older leave drafts stored the employee's raw chat as `message` and
        # could also have a separate `reason`. Present one canonical form field.
        if isinstance(draft, dict) and draft.get("action") == "hr.review_leave":
            draft_inputs = dict(draft.get("inputs") or {})
            if not draft_inputs.get("reason"):
                draft_inputs["reason"] = draft_inputs.pop("message", "")
            else:
                draft_inputs.pop("message", None)
            draft["inputs"] = draft_inputs
        return {
            "draft": (
                {**draft, "revision": int(row.get("active_draft_revision") or 0)}
                if isinstance(draft, dict) and draft.get("status") == "active"
                else None
            ),
            "revision": int(row.get("active_draft_revision") or 0),
            "submitting": _is_submitting(draft),
        }

    def save_active_draft(
        self,
        user_id: str,
        thread_id: str,
        draft: dict[str, Any],
        *,
        expected_revision: int,
    ) -> int | None:
        """Lưu draft bằng compare-and-swap để không ghi đè thay đổi từ tab khác.

        Trả `None` khi lệch phiên bản, hoặc khi bản nháp trước đang được gửi (mọi đổi trạng thái đều tăng phiên bản
        nên kiểm tra trước rồi mới compare-and-swap vẫn an toàn).
        """
        state = self.get_draft_state(user_id, thread_id)
        if state is not None and state["submitting"]:
            return None
        payload = dict(redact(draft))
        payload["status"] = "active"
        next_revision = int(expected_revision) + 1
        now = now_vn().isoformat()
        changed = self._execute(
            "UPDATE chat_threads SET active_draft_json = ?, active_draft_revision = ?, updated_at = ? "
            "WHERE thread_id = ? AND user_id = ? AND active_draft_revision = ?",
            (
                json.dumps(payload, ensure_ascii=False, default=str),
                next_revision,
                now,
                thread_id,
                user_id,
                int(expected_revision),
            ),
        )
        return next_revision if changed == 1 else None

    def close_active_draft(
        self,
        user_id: str,
        thread_id: str,
        draft_id: str,
        *,
        expected_revision: int,
        status: str,
    ) -> int | None:
        if status not in {"submitting", "cancelled", "superseded"}:
            raise ValueError("Trạng thái đóng draft không hợp lệ.")
        next_revision = int(expected_revision) + 1
        if self._pool is not None:
            with self._pool.connection() as conn:
                sql = self._sql(
                    "UPDATE chat_threads SET active_draft_json = jsonb_set(jsonb_set(active_draft_json::jsonb, "
                    "'{status}', to_jsonb(?::text)), '{submitting_at}', to_jsonb(?::text)), "
                    "active_draft_revision = ?, updated_at = ? WHERE thread_id = ? AND user_id = ? "
                    "AND active_draft_revision = ? AND active_draft_json::jsonb->>'draft_id' = ? "
                    "AND active_draft_json::jsonb->>'status' = 'active'"
                )
                now = now_vn().isoformat()
                changed = conn.execute(
                    sql,
                    (status, now, next_revision, now, thread_id, user_id, int(expected_revision), draft_id),
                ).rowcount
        else:
            assert self._sqlite is not None
            with self._lock:
                row = self._sqlite.execute(
                    "SELECT active_draft_json FROM chat_threads WHERE thread_id = ? AND user_id = ? "
                    "AND active_draft_revision = ?",
                    (thread_id, user_id, int(expected_revision)),
                ).fetchone()
                if row is None:
                    return None
                try:
                    draft = json.loads(str(row["active_draft_json"] or "{}"))
                except ValueError:
                    return None
                if not isinstance(draft, dict) or draft.get("draft_id") != draft_id or draft.get("status") != "active":
                    return None
                draft["status"] = status
                draft["submitting_at"] = now_vn().isoformat()
                changed = self._sqlite.execute(
                    "UPDATE chat_threads SET active_draft_json = ?, active_draft_revision = ?, updated_at = ? "
                    "WHERE thread_id = ? AND user_id = ? AND active_draft_revision = ?",
                    (
                        json.dumps(dict(redact(draft)), ensure_ascii=False, default=str),
                        next_revision,
                        now_vn().isoformat(),
                        thread_id,
                        user_id,
                        int(expected_revision),
                    ),
                ).rowcount
                self._sqlite.commit()
        return next_revision if changed == 1 else None

    def get_owner(self, thread_id: str) -> str | None:
        row = self._fetchone("SELECT user_id FROM chat_threads WHERE thread_id = ?", (thread_id,))
        return str(row["user_id"]) if row is not None else None

    def mark_draft_outcome_unknown(
        self,
        user_id: str,
        thread_id: str,
        draft_id: str,
        *,
        expected_revision: int,
        run_id: str,
    ) -> int | None:
        """Đánh dấu draft đã gửi nhưng chưa rõ kết cục (cần đối soát), không cho gửi lại.

        Chỉ chuyển từ `submitting` và chỉ khi revision chưa đổi; draft ở trạng thái này không còn `active`
        nên `get_draft_state` không trả về và việc gửi lại bị từ chối 409.
        """
        next_revision = int(expected_revision) + 1
        if self._pool is not None:
            with self._pool.connection() as conn:
                sql = self._sql(
                    "UPDATE chat_threads SET active_draft_json = jsonb_set(jsonb_set(active_draft_json::jsonb, "
                    "'{status}', to_jsonb(?::text)), '{unknown_run_id}', to_jsonb(?::text)), "
                    "active_draft_revision = ?, updated_at = ? WHERE thread_id = ? AND user_id = ? "
                    "AND active_draft_revision = ? AND active_draft_json::jsonb->>'draft_id' = ? "
                    "AND active_draft_json::jsonb->>'status' = 'submitting'"
                )
                changed = conn.execute(
                    sql,
                    (
                        "outcome_unknown",
                        run_id,
                        next_revision,
                        now_vn().isoformat(),
                        thread_id,
                        user_id,
                        int(expected_revision),
                        draft_id,
                    ),
                ).rowcount
        else:
            assert self._sqlite is not None
            with self._lock:
                row = self._sqlite.execute(
                    "SELECT active_draft_json FROM chat_threads WHERE thread_id = ? AND user_id = ? "
                    "AND active_draft_revision = ?",
                    (thread_id, user_id, int(expected_revision)),
                ).fetchone()
                if row is None:
                    return None
                try:
                    draft = json.loads(str(row["active_draft_json"] or "{}"))
                except ValueError:
                    return None
                if (
                    not isinstance(draft, dict)
                    or draft.get("draft_id") != draft_id
                    or draft.get("status") != "submitting"
                ):
                    return None
                draft["status"] = "outcome_unknown"
                draft["unknown_run_id"] = run_id
                changed = self._sqlite.execute(
                    "UPDATE chat_threads SET active_draft_json = ?, active_draft_revision = ?, updated_at = ? "
                    "WHERE thread_id = ? AND user_id = ? AND active_draft_revision = ?",
                    (
                        json.dumps(dict(redact(draft)), ensure_ascii=False, default=str),
                        next_revision,
                        now_vn().isoformat(),
                        thread_id,
                        user_id,
                        int(expected_revision),
                    ),
                ).rowcount
                self._sqlite.commit()
        return next_revision if changed == 1 else None

    def finish_active_draft(self, user_id: str, thread_id: str, draft_id: str, *, expected_revision: int) -> int | None:
        """Đóng hẳn bản nháp đã gửi thành công (`submitting` → `created`)."""
        return self._leave_submitting(user_id, thread_id, draft_id, expected_revision, "created")

    def reopen_active_draft(self, user_id: str, thread_id: str, draft_id: str, *, expected_revision: int) -> int | None:
        """Mở lại bản nháp khi gửi chắc chắn chưa ghi gì. Phiên bản chỉ tăng, không lùi về số cũ."""
        return self._leave_submitting(user_id, thread_id, draft_id, expected_revision, "active")

    def _leave_submitting(
        self, user_id: str, thread_id: str, draft_id: str, expected_revision: int, status: str
    ) -> int | None:
        row = self._fetchone(
            "SELECT active_draft_json FROM chat_threads WHERE thread_id = ? AND user_id = ? "
            "AND active_draft_revision = ?",
            (thread_id, user_id, int(expected_revision)),
        )
        if row is None:
            return None
        try:
            draft = json.loads(str(row.get("active_draft_json") or "{}"))
        except ValueError:
            return None
        if not isinstance(draft, dict) or draft.get("draft_id") != draft_id or draft.get("status") != "submitting":
            return None
        draft["status"] = status
        draft.pop("submitting_at", None)
        next_revision = int(expected_revision) + 1
        changed = self._execute(
            "UPDATE chat_threads SET active_draft_json = ?, active_draft_revision = ?, updated_at = ? "
            "WHERE thread_id = ? AND user_id = ? AND active_draft_revision = ?",
            (
                json.dumps(dict(redact(draft)), ensure_ascii=False, default=str),
                next_revision,
                now_vn().isoformat(),
                thread_id,
                user_id,
                int(expected_revision),
            ),
        )
        return next_revision if changed == 1 else None

    def ensure_thread(self, thread_id: str, user_id: str, title: str = "") -> dict[str, Any]:
        row = self._fetchone("SELECT * FROM chat_threads WHERE thread_id = ?", (thread_id,))
        if row is not None:
            if str(row["user_id"]) != user_id:
                raise PermissionError("thread_owner_mismatch")
            return row
        now = now_vn().isoformat()
        clean_title = _make_title(redact_text(title))
        self._execute(
            "INSERT INTO chat_threads (thread_id, user_id, title, summary, compacted_until_id, created_at, updated_at) "
            "VALUES (?, ?, ?, '', 0, ?, ?)",
            (thread_id, user_id, clean_title, now, now),
        )
        created = self._fetchone("SELECT * FROM chat_threads WHERE thread_id = ?", (thread_id,))
        assert created is not None
        return created

    def record_turn(
        self,
        *,
        thread_id: str,
        user_id: str,
        run_id: str,
        user_message: str,
        assistant_answer: str,
        route: str,
        intent: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        safe_user_msg = redact_text(user_message)
        safe_answer = redact_text(assistant_answer)
        safe_meta = redact(meta or {})
        thread = self.ensure_thread(thread_id, user_id, title=safe_user_msg)
        now = now_vn().isoformat()
        self._execute(
            "INSERT INTO chat_turns "
            "(thread_id, run_id, user_message, assistant_answer, route, intent, meta_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                thread_id,
                run_id,
                safe_user_msg,
                safe_answer,
                route,
                intent,
                json.dumps(safe_meta, ensure_ascii=False, default=str),
                now,
            ),
        )
        new_title = str(thread["title"] or "") or _make_title(safe_user_msg)
        if clean_title := _make_title(safe_user_msg):
            if new_title == "Cuộc trò chuyện mới":
                new_title = clean_title
        summary = redact_text(str(thread.get("summary") or ""))
        compacted_until_id = int(thread.get("compacted_until_id") or 0)

        # Nén cuốn chiếu các lượt cũ vượt quá cửa sổ giữ nguyên vẹn (bỏ qua lượt lỗi mạng tạm thời).
        valid_turns = self._fetchall(
            "SELECT id, user_message, assistant_answer, route, intent FROM chat_turns "
            "WHERE thread_id = ? AND route != 'error' ORDER BY id ASC",
            (thread_id,),
        )
        if len(valid_turns) > self.window_turns:
            older = valid_turns[: -self.window_turns]
            to_compact = [t for t in older if int(t["id"]) > compacted_until_id]
            if to_compact:
                summary = redact_text(_compact_turns_into_summary(summary, to_compact))
                compacted_until_id = int(to_compact[-1]["id"])

        self._execute(
            "UPDATE chat_threads SET title = ?, summary = ?, compacted_until_id = ?, updated_at = ? "
            "WHERE thread_id = ? AND user_id = ?",
            (new_title, summary, compacted_until_id, now, thread_id, user_id),
        )

    def get_context(self, thread_id: str, user_id: str) -> tuple[str, list[dict[str, str]]]:
        """Trả về `(compacted_summary, recent_turns)` trong ngân sách `max_context_chars`."""
        thread = self._fetchone("SELECT * FROM chat_threads WHERE thread_id = ?", (thread_id,))
        if thread is None:
            return "", []
        if str(thread["user_id"]) != user_id:
            raise PermissionError("thread_owner_mismatch")

        summary = str(thread.get("summary") or "")
        rows = self._fetchall(
            "SELECT user_message, assistant_answer, route, intent FROM chat_turns "
            "WHERE thread_id = ? AND route != 'error' ORDER BY id DESC LIMIT ?",
            (thread_id, self.window_turns),
        )
        rows.reverse()
        recent = [
            {
                "user": _clip(str(r["user_message"]), DEFAULT_MAX_TURN_CHARS),
                "assistant": _clip(str(r["assistant_answer"]), DEFAULT_MAX_TURN_CHARS),
                "route": str(r["route"] or ""),
                "intent": str(r["intent"] or ""),
            }
            for r in rows
        ]
        # Nếu tổng ký tự vẫn vượt ngưỡng cửa sổ ngữ cảnh thì nén thêm các lượt đầu danh sách `recent`.
        budget = self.max_context_chars
        dropped: list[dict[str, str]] = []
        while (
            len(recent) > 1 and (len(summary) + sum(len(t["user"]) + len(t["assistant"]) + 24 for t in recent)) > budget
        ):
            dropped.append(recent.pop(0))
        if dropped:
            summary = _compact_turns_into_summary(
                summary,
                [
                    {
                        "user_message": t["user"],
                        "assistant_answer": t["assistant"],
                        "route": t["route"],
                        "intent": t["intent"],
                    }
                    for t in dropped
                ],
            )
        return summary, recent

    def list_threads(self, user_id: str, limit: int = 30) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT t.thread_id, t.title, t.summary, t.created_at, t.updated_at, "
            "COUNT(m.id) AS turn_count "
            "FROM chat_threads t "
            "LEFT JOIN chat_turns m ON m.thread_id = t.thread_id "
            "WHERE t.user_id = ? "
            "GROUP BY t.thread_id, t.title, t.summary, t.created_at, t.updated_at "
            "ORDER BY t.updated_at DESC LIMIT ?",
            (user_id, max(1, min(int(limit), 100))),
        )
        return [
            {
                "thread_id": str(r["thread_id"]),
                "title": str(r["title"]),
                "summary": str(r["summary"] or ""),
                "turn_count": int(r["turn_count"] or 0),
                "created_at": str(r["created_at"]),
                "updated_at": str(r["updated_at"]),
            }
            for r in rows
        ]

    def get_thread(self, user_id: str, thread_id: str) -> dict[str, Any] | None:
        thread = self._fetchone(
            "SELECT thread_id, user_id, title, summary, created_at, updated_at FROM chat_threads WHERE thread_id = ?",
            (thread_id,),
        )
        if thread is None or str(thread["user_id"]) != user_id:
            return None
        turns_rows = self._fetchall(
            "SELECT run_id, user_message, assistant_answer, route, intent, meta_json, created_at "
            "FROM chat_turns WHERE thread_id = ? ORDER BY id ASC",
            (thread_id,),
        )
        turns: list[dict[str, Any]] = []
        for r in turns_rows:
            try:
                meta = json.loads(str(r.get("meta_json") or "{}"))
            except ValueError:
                meta = {}
            turns.append(
                {
                    "run_id": str(r["run_id"]),
                    "user_message": str(r["user_message"]),
                    "assistant_answer": str(r["assistant_answer"]),
                    "route": str(r["route"]),
                    "intent": str(r["intent"] or ""),
                    "meta": meta if isinstance(meta, dict) else {},
                    "created_at": str(r["created_at"]),
                }
            )
        return {
            "thread_id": str(thread["thread_id"]),
            "title": str(thread["title"]),
            "summary": str(thread["summary"] or ""),
            "created_at": str(thread["created_at"]),
            "updated_at": str(thread["updated_at"]),
            "turns": turns,
            "active_draft": (self.get_draft_state(user_id, thread_id) or {}).get("draft"),
        }

    def delete_thread(self, user_id: str, thread_id: str) -> bool:
        thread = self._fetchone("SELECT user_id FROM chat_threads WHERE thread_id = ?", (thread_id,))
        if thread is None or str(thread["user_id"]) != user_id:
            return False
        self._execute("DELETE FROM chat_turns WHERE thread_id = ?", (thread_id,))
        deleted = self._execute("DELETE FROM chat_threads WHERE thread_id = ? AND user_id = ?", (thread_id, user_id))
        return deleted > 0

    def purge_expired(self, retention_days: int | None = None) -> int:
        """Xoá các phiên chat quá thời hạn lưu giữ (`retention_days`, mặc định 30 ngày)."""
        days = self.retention_days if retention_days is None else max(0, retention_days)
        cutoff = (now_vn() - timedelta(days=days)).isoformat()
        rows = self._fetchall("SELECT thread_id FROM chat_threads WHERE updated_at < ?", (cutoff,))
        count = 0
        for row in rows:
            tid = str(row["thread_id"])
            self._execute("DELETE FROM chat_turns WHERE thread_id = ?", (tid,))
            count += self._execute("DELETE FROM chat_threads WHERE thread_id = ?", (tid,))
        return count

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None
        if self._sqlite is not None:
            with self._lock:
                self._sqlite.close()
            self._sqlite = None
