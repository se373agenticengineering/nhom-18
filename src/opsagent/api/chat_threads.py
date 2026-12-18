"""Lưu trữ phiên hội thoại `/assistant` và quản lý cửa sổ ngữ cảnh (context window + compaction).

Mỗi phiên (`thread_id`) gắn chặt với đúng một `user_id` phía server:
- Lưu toàn bộ các lượt hỏi–đáp (`chat_turns`) để người dùng mở lại lịch sử trên giao diện `/assistant`.
- Quản lý ngữ cảnh gửi cho LLM theo token: mọi lượt chưa compact đi nguyên văn (không giới hạn 6 lượt hay độ dài mỗi
  tin; DB luôn giữ nguyên văn). Ước lượng vượt `CONTEXT_COMPACT_AT` thì nén các lượt cũ xuống `CONTEXT_COMPACT_TO` rồi
  lưu bản tóm tắt + mốc `compacted_until_id` vào DB, nên giữa hai lần compact phần đầu prompt không đổi (trúng cache).
  Truyền `window_turns` thì dùng chế độ cũ theo số lượt (test và tương thích ngược).
- Hỗ trợ SQLite cục bộ (`var/chat_threads.db`) và Neon PostgreSQL khi bật `OPSAGENT_USE_CLOUD_DB=1`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from opsagent.core.checkpointer import resolve_postgres_url
from opsagent.core.context import (
    MAX_LIST_ITEMS,
    Checkpoint,
    CheckpointDraft,
    Summarizer,
    check_checkpoint,
    parse_checkpoint,
)
from opsagent.core.schemas import Message, now_vn
from opsagent.core.trace import REDACTED, redact

log = logging.getLogger(__name__)

DEFAULT_WINDOW_TURNS = 6
DEFAULT_MAX_TURN_CHARS = 420
DEFAULT_MAX_CONTEXT_CHARS = 3200
DEFAULT_MAX_SUMMARY_CHARS = 900
DEFAULT_RETENTION_DAYS = 30

# Chế độ theo token (mặc định). Tiếng Việt có dấu nhiều token hơn tiếng Anh nên ước lượng 2 ký tự/token.
CHARS_PER_TOKEN = 2
_MIN_CLIP_CHARS = 1_000  # lượt cuối luôn còn đủ đầu và đuôi để đọc được
_SUMMARY_RESERVE_TOKENS = 2_000  # chừa chỗ cho bản tóm tắt sắp viết ở lần nén đầu
MAX_MESSAGE_CHARS = 20_000  # một tin dài hơn mức này: DB giữ bản gốc, context chỉ nhận bản rút gọn
SUMMARY_TIMEOUT_SECONDS = 20.0  # LLM viết tóm tắt quá lâu thì dùng bản dựng bằng code
_TURN_OVERHEAD_TOKENS = 8
_APPROVAL_ID_RE = re.compile(r"\bapr_[A-Za-z0-9_]+\b")
_SEQUENCE_RE = re.compile(r"compaction #(\d+)")


class ContextTooLargeError(RuntimeError):
    """Prompt ước lượng vẫn vượt `CONTEXT_HARD_LIMIT` sau khi compact: không gửi lên model."""


@dataclass(frozen=True)
class ContextLimits:
    """Ngưỡng context (token ước lượng): compact khi vượt `compact_at`, nén xuống `compact_to`,
    không gửi quá `hard_limit`.

    `prompt_overhead` là phần cố định ngoài lịch sử chat (prompt hệ thống, danh mục action) cộng vào mọi ước lượng.
    """

    compact_at: int = 70_000
    compact_to: int = 25_000
    hard_limit: int = 90_000
    prompt_overhead: int = 12_000

    @classmethod
    def from_env(cls) -> ContextLimits:
        def read(name: str, default: int) -> int:
            try:
                value = int(os.getenv(name, "") or default)
            except ValueError:
                return default
            return value if value > 0 else default

        compact_at = read("CONTEXT_COMPACT_AT", cls.compact_at)
        hard = max(read("CONTEXT_HARD_LIMIT", cls.hard_limit), compact_at)
        compact_to = min(read("CONTEXT_COMPACT_TO", cls.compact_to), compact_at)
        return cls(compact_at, compact_to, hard, read("CONTEXT_PROMPT_OVERHEAD", cls.prompt_overhead))


def estimate_text_tokens(text: str) -> int:
    return len(text or "") // CHARS_PER_TOKEN + 1


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    try:
        meta = json.loads(str(row.get("meta_json") or "{}"))
    except ValueError:
        return {}
    return meta if isinstance(meta, dict) else {}


def shrink_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Rút gọn tin quá dài khi đưa vào context (giữ đầu và đuôi); bản gốc vẫn nằm trong DB."""
    if len(text) <= limit:
        return text
    head, tail = int(limit * 0.6), int(limit * 0.3)
    omitted = len(text) - head - tail
    return (
        f"{text[:head]}\n[... {omitted} characters omitted from this message; full text is stored ...]\n{text[-tail:]}"
    )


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
        window_turns: int | None = None,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        limits: ContextLimits | None = None,
        summarizer: Summarizer | None = None,
    ) -> None:
        """`window_turns=None` (mặc định): quản lý theo token. Truyền số lượt thì dùng chế độ cũ (cửa sổ theo lượt).

        `summarizer`: nhờ LLM viết các mục mềm của bản tóm tắt (`core.context.llm_summarizer`); lỗi thì dùng bản dựng
        bằng code.
        """
        self.db_dir = Path(db_dir)
        self.limits = limits or ContextLimits.from_env()
        self.summarizer = summarizer
        self.window_turns = max(1, window_turns) if window_turns is not None else None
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
        tokens_in: int | None = None,
    ) -> None:
        """`tokens_in`: token đầu vào thật của lượt gọi LLM chính (nếu biết), dùng để đo kích thước context lần sau."""
        safe_user_msg = redact_text(user_message)
        safe_answer = redact_text(assistant_answer)
        safe_meta = redact(meta or {})
        thread = self.ensure_thread(thread_id, user_id, title=safe_user_msg)
        if tokens_in:
            # Khoá không chứa chữ "token" vì `redact` che mọi khoá như vậy. `ctx_until`: mốc compact lúc gọi,
            # số đo chỉ còn đúng khi mốc này chưa đổi.
            safe_meta = {
                **safe_meta,
                "prompt_size": int(tokens_in),
                "ctx_until": int(thread.get("compacted_until_id") or 0),
            }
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
        valid_turns = (
            self._fetchall(
                "SELECT id, user_message, assistant_answer, route, intent FROM chat_turns "
                "WHERE thread_id = ? AND route != 'error' ORDER BY id ASC",
                (thread_id,),
            )
            if self.window_turns is not None
            else []
        )
        if self.window_turns is not None and len(valid_turns) > self.window_turns:
            older = valid_turns[: -self.window_turns]
            to_compact = [t for t in older if int(t["id"]) > compacted_until_id]
            if to_compact:
                summary = redact_text(_compact_turns_into_summary(summary, to_compact))
                compacted_until_id = int(to_compact[-1]["id"])

        if self.window_turns is None:
            # Chế độ token: chỉ `_compact` (compare-and-swap) được ghi mốc nén, tránh run song song ghi đè mốc cũ.
            self._execute(
                "UPDATE chat_threads SET title = ?, updated_at = ? WHERE thread_id = ? AND user_id = ?",
                (new_title, now, thread_id, user_id),
            )
        else:
            self._execute(
                "UPDATE chat_threads SET title = ?, summary = ?, compacted_until_id = ?, updated_at = ? "
                "WHERE thread_id = ? AND user_id = ?",
                (new_title, summary, compacted_until_id, now, thread_id, user_id),
            )

    def get_context(self, thread_id: str, user_id: str, *, pending_chars: int = 0) -> tuple[str, list[dict[str, str]]]:
        """Trả về `(tóm tắt đã compact, các lượt chưa compact)` để dựng context cho LLM.

        Chế độ theo token (mặc định): các lượt giữ nguyên văn (tin quá 20.000 ký tự thì rút gọn trong context, DB giữ
        bản gốc). Ước lượng (kèm `pending_chars` của tin sắp gửi) vượt `compact_at` thì compact và lưu vào DB.
        Ném `ContextTooLargeError` nếu sau khi compact vẫn vượt `hard_limit`.
        """
        thread = self._fetchone("SELECT * FROM chat_threads WHERE thread_id = ?", (thread_id,))
        if thread is None:
            # Lượt đầu chưa có lịch sử vẫn phải qua ngưỡng cứng: prompt cố định và tin đang gửi.
            first = self.limits.prompt_overhead + pending_chars // CHARS_PER_TOKEN + 1
            if self.window_turns is None and first > self.limits.hard_limit:
                raise ContextTooLargeError(f"context ước lượng {first} token vượt giới hạn {self.limits.hard_limit}")
            return "", []
        if str(thread["user_id"]) != user_id:
            raise PermissionError("thread_owner_mismatch")
        if self.window_turns is not None:
            return self._legacy_context(thread_id, thread)
        return self._token_context(thread_id, user_id, thread, pending_chars)

    def _legacy_context(self, thread_id: str, thread: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
        """Chế độ cũ (`window_turns` được truyền): cửa sổ theo số lượt, mỗi tin bị cắt ngắn, ngân sách ký tự."""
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

    # -- chế độ theo token ------------------------------------------------------------

    def _context_rows(self, thread_id: str, after_id: int) -> list[dict[str, Any]]:
        rows = self._fetchall(
            "SELECT id, user_message, assistant_answer, route, intent, meta_json FROM chat_turns "
            "WHERE thread_id = ? AND route != 'error' AND id > ? ORDER BY id ASC",
            (thread_id, after_id),
        )
        for row in rows:
            row["ctx_clip"] = int(_meta(row).get("ctx_clip") or 0)
        return rows

    @staticmethod
    def _turn_tokens(row: dict[str, Any]) -> int:
        limit = row.get("ctx_clip") or MAX_MESSAGE_CHARS
        return (
            estimate_text_tokens(shrink_message(str(row["user_message"]), limit))
            + estimate_text_tokens(shrink_message(str(row["assistant_answer"]), limit))
            + _TURN_OVERHEAD_TOKENS
        )

    def _clip_last_turn(self, row: dict[str, Any], budget_tokens: int) -> None:
        """Rút gọn bản đưa vào context của lượt còn lại cho vừa ngân sách; DB giữ nguyên văn.

        Mức cắt lưu vào `meta_json` để các lượt sau dựng lại đúng cùng một đoạn đầu prompt.
        """
        chars = max(budget_tokens - _TURN_OVERHEAD_TOKENS, 0) * CHARS_PER_TOKEN
        short = min(len(str(row["user_message"])), len(str(row["assistant_answer"])))
        row["ctx_clip"] = max(chars - min(short, chars // 2), _MIN_CLIP_CHARS)
        meta = {**_meta(row), "ctx_clip": row["ctx_clip"]}
        self._execute(
            "UPDATE chat_turns SET meta_json = ? WHERE id = ?", (json.dumps(meta, ensure_ascii=False), row["id"])
        )

    def _estimate_prompt(
        self, thread_id: str, thread: dict[str, Any], summary: str, rows: list[dict[str, Any]], pending_chars: int
    ) -> int:
        """Token ước lượng của prompt kế tiếp: lấy số lớn hơn giữa ước lượng theo ký tự và số đo thật của lượt trước."""
        pending = pending_chars // CHARS_PER_TOKEN + 1
        by_text = (
            self.limits.prompt_overhead
            + (estimate_text_tokens(summary) if summary else 0)
            + sum(self._turn_tokens(r) for r in rows)
            + pending
        )
        last = self._fetchone(
            "SELECT meta_json, assistant_answer FROM chat_turns WHERE thread_id = ? AND route != 'error' "
            "ORDER BY id DESC LIMIT 1",
            (thread_id,),
        )
        measured = 0
        # Lượt cuối đã bị cắt thì số đo cũ lớn hơn prompt sắp gửi, chỉ dùng ước lượng theo ký tự.
        if last is not None and not (rows and rows[-1].get("ctx_clip")):
            try:
                meta = json.loads(str(last["meta_json"] or "{}"))
            except ValueError:
                meta = {}
            if (
                isinstance(meta, dict)
                and int(meta.get("prompt_size") or 0) > 0
                and int(meta.get("ctx_until", -1)) == int(thread.get("compacted_until_id") or 0)
            ):
                measured = int(meta["prompt_size"]) + estimate_text_tokens(str(last["assistant_answer"])) + pending
        return max(by_text, measured)

    def _token_context(
        self, thread_id: str, user_id: str, thread: dict[str, Any], pending_chars: int
    ) -> tuple[str, list[dict[str, str]]]:
        summary = str(thread.get("summary") or "")
        rows = self._context_rows(thread_id, int(thread.get("compacted_until_id") or 0))
        total = self._estimate_prompt(thread_id, thread, summary, rows, pending_chars)
        # Phần không nén được (prompt cố định, tin đang gửi) trừ vào ngân sách, cùng cách tính với ngưỡng kích hoạt.
        fixed = self.limits.prompt_overhead + pending_chars // CHARS_PER_TOKEN + 1
        over = total > self.limits.compact_at
        if over and rows:
            # Bản tóm tắt mới lớn hơn bản cũ nên đo lại sau khi nén, còn vượt đích thì nén thêm.
            for _ in range(3):
                before = int(thread.get("compacted_until_id") or 0)
                summary, thread, rows = self._compact(
                    thread_id, user_id, thread, summary, rows, self.limits.compact_to, fixed
                )
                total = self._estimate_prompt(thread_id, thread, summary, rows, pending_chars)
                stalled = int(thread.get("compacted_until_id") or 0) == before
                if total <= self.limits.compact_to or len(rows) <= 1 or stalled:
                    break
        if total > self.limits.hard_limit and len(rows) > 1:
            summary, thread, rows = self._compact(thread_id, user_id, thread, summary, rows, 0)
            total = self._estimate_prompt(thread_id, thread, summary, rows, pending_chars)
        over = over or total > self.limits.hard_limit
        if over and len(rows) == 1 and total > self.limits.compact_to:
            left = self.limits.compact_to - fixed - (estimate_text_tokens(summary) if summary else 0)
            self._clip_last_turn(rows[0], left)
            total = self._estimate_prompt(thread_id, thread, summary, rows, pending_chars)
        if total > self.limits.hard_limit:
            raise ContextTooLargeError(f"context ước lượng {total} token vượt giới hạn {self.limits.hard_limit}")
        recent = [
            {
                "user": shrink_message(str(r["user_message"]), r.get("ctx_clip") or MAX_MESSAGE_CHARS),
                "assistant": shrink_message(str(r["assistant_answer"]), r.get("ctx_clip") or MAX_MESSAGE_CHARS),
                "route": str(r["route"] or ""),
                "intent": str(r["intent"] or ""),
            }
            for r in rows
        ]
        return summary, recent

    def _compact(
        self,
        thread_id: str,
        user_id: str,
        thread: dict[str, Any],
        summary: str,
        rows: list[dict[str, Any]],
        keep_tokens: int,
        fixed_tokens: int = 0,
    ) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        """Nén các lượt cũ vào bản tóm tắt, giữ lại các lượt mới nhất (ít nhất một lượt) sao cho phần cố định
        `fixed_tokens`, bản tóm tắt và các lượt giữ lại cùng vừa trong `keep_tokens`.

        Kết quả được lưu (`summary`, `compacted_until_id`) nên lần gọi sau và các lượt kế tiếp dùng đúng bản này:
        phần đầu prompt không đổi cho tới lần compact kế tiếp.
        """
        reserve = max(estimate_text_tokens(summary) if summary else 0, min(_SUMMARY_RESERVE_TOKENS, keep_tokens // 5))
        budget = max(keep_tokens - fixed_tokens - reserve, 0)
        kept = 0
        split = len(rows) - 1
        for i in range(len(rows) - 1, -1, -1):
            kept += self._turn_tokens(rows[i])
            if kept > budget:
                break
            split = i
        to_compact, remaining = rows[:split] if split > 0 else [], rows[split:] if split > 0 else rows
        if not to_compact:
            return summary, thread, rows
        old_until = int(thread.get("compacted_until_id") or 0)
        new_summary = redact_text(self._build_summary(thread_id, user_id, thread, summary, to_compact))
        new_until = int(to_compact[-1]["id"])
        changed = self._execute(
            "UPDATE chat_threads SET summary = ?, compacted_until_id = ? "
            "WHERE thread_id = ? AND user_id = ? AND compacted_until_id = ?",
            (new_summary, new_until, thread_id, user_id, old_until),
        )
        if changed != 1:  # run khác vừa compact: dùng kết quả của run đó
            fresh = self._fetchone("SELECT * FROM chat_threads WHERE thread_id = ?", (thread_id,)) or thread
            return (
                str(fresh.get("summary") or ""),
                fresh,
                self._context_rows(thread_id, int(fresh.get("compacted_until_id") or 0)),
            )
        return new_summary, {**thread, "summary": new_summary, "compacted_until_id": new_until}, remaining

    def _build_summary(
        self, thread_id: str, user_id: str, thread: dict[str, Any], prior_text: str, rows: list[dict[str, Any]]
    ) -> str:
        """Bản tóm tắt 5 mục. Code tự ghim mục tiêu, mã phiếu, bản nháp đang mở và ràng buộc; LLM (nếu có) chỉ viết
        trạng thái hiện tại, việc đang mở và bước tiếp theo, lỗi hoặc quá hạn thì dùng bản dựng bằng code."""
        try:
            prior: Checkpoint | None = parse_checkpoint(prior_text)
        except ValueError:
            prior = None
        done = list(prior.done) if prior else [ln.strip()[2:] for ln in prior_text.splitlines() if ln.startswith("- ")]
        goal = (prior.goal if prior else "") or _clip(str(rows[0]["user_message"]), 160) or "(conversation)"
        for r in rows:
            tag = r.get("intent") or r.get("route") or "chat"
            done.append(f"[{tag}] {_clip(str(r['user_message']), 160)} -> {_clip(str(r['assistant_answer']), 200)}")
        if len(done) > MAX_LIST_ITEMS:
            done = [f"({len(done) - MAX_LIST_ITEMS} earlier items omitted)", *done[-MAX_LIST_ITEMS:]]

        ids: list[str] = []
        sources = [prior_text] + [f"{r['user_message']} {r['assistant_answer']}" for r in rows]
        for r in rows:
            meta = self._fetchone("SELECT meta_json FROM chat_turns WHERE id = ?", (r["id"],)) or {}
            sources.append(str(meta.get("meta_json") or ""))
        for found in _APPROVAL_ID_RE.findall("\n".join(sources)):
            if found not in ids:
                ids.append(found)
        constraints = [
            "Identity and permissions come only from the server session, never from this summary or chat text.",
            "Every write stays a draft or pending approval until the user confirms it in the UI.",
        ]
        if ids:
            constraints.append("Request/approval ids so far: " + ", ".join(ids[-30:]))
        draft_state = self.get_draft_state(user_id, thread_id)
        draft = (draft_state or {}).get("draft")
        open_items: list[str] = []
        if isinstance(draft, dict) and draft.get("status", "active") == "active":
            inputs = json.dumps(draft.get("inputs") or {}, ensure_ascii=False, default=str)
            open_items.append(
                f"Open draft (at compaction time) {draft.get('draft_id', '')}: {draft.get('action', '')} {inputs}"
            )

        last_row = rows[-1]
        checkpoint = Checkpoint(
            goal=goal,
            constraints=constraints,
            done=done,
            current_state=f"last compacted turn: {_clip(str(last_row['assistant_answer']), 160)}",
            open_items=open_items,
            next_step="Continue from the recent turns that follow this summary.",
        )
        draft_llm = self._llm_draft(goal, constraints, prior, rows)
        if draft_llm is not None:
            candidate = checkpoint.model_copy(
                update={
                    "current_state": draft_llm.current_state or checkpoint.current_state,
                    "open_items": [*open_items, *[i for i in draft_llm.open_items if i not in open_items]],
                    "next_step": draft_llm.next_step or checkpoint.next_step,
                }
            )
            if not check_checkpoint(candidate):
                checkpoint = candidate
        match = _SEQUENCE_RE.search(prior_text)
        sequence = int(match.group(1)) + 1 if match else 1
        return checkpoint.to_markdown(sequence, "token_limit")

    def _llm_draft(
        self, goal: str, constraints: list[str], prior: Checkpoint | None, rows: list[dict[str, Any]]
    ) -> CheckpointDraft | None:
        """Gọi summarizer có hạn chót; mọi lỗi (kể cả quá hạn) trả None để dùng bản dựng bằng code."""
        if self.summarizer is None:
            return None
        transcript: list[Message] = []
        for r in rows:
            transcript.append(Message(role="user", content=_clip(str(r["user_message"]), 600)))
            transcript.append(Message(role="assistant", content=_clip(str(r["assistant_answer"]), 600)))
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ctx-summary")
        try:
            return pool.submit(self.summarizer, goal, constraints, prior, transcript).result(
                timeout=SUMMARY_TIMEOUT_SECONDS
            )
        except FutureTimeout:
            log.warning("Tóm tắt bằng LLM quá %.0f giây; dùng bản dựng bằng code.", SUMMARY_TIMEOUT_SECONDS)
        except Exception as exc:  # noqa: BLE001 - tóm tắt lỗi không được làm hỏng request của người dùng
            log.warning("Tóm tắt bằng LLM lỗi (%s); dùng bản dựng bằng code.", type(exc).__name__)
        finally:
            pool.shutdown(wait=False)
        return None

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
