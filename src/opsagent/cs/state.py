"""Lưu bền `CSCaseState` trên SQLite và nén ngữ cảnh bằng `opsagent.core.context` (Sub-issue D)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from opsagent.core.context import CompactionConfig, CompactionEvent, ContextCompactor, ToolOutputArchive
from opsagent.core.schemas import Message, ToolCall
from opsagent.core.trace import Tracer
from opsagent.cs.schemas import CSCaseState

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cs_cases (
    case_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL UNIQUE,
    customer_id TEXT,
    customer_email TEXT NOT NULL,
    category TEXT NOT NULL,
    status TEXT NOT NULL,
    response_deadline TEXT NOT NULL,
    state_json TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cs_cases_updated ON cs_cases (updated_at DESC);

CREATE TABLE IF NOT EXISTS cs_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    turn_no INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (case_id, turn_no),
    FOREIGN KEY (case_id) REFERENCES cs_cases (case_id)
);
"""


class CaseVersionConflictError(RuntimeError):
    """Phát sinh khi hai luồng cập nhật cùng một case CSKH dựa trên phiên bản cũ."""

    code = "version_conflict"
    status_code = 409

    def __init__(self, case_id: str, expected_version: int, actual_version: int) -> None:
        self.case_id = case_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Xung đột phiên bản trên case {case_id} (đọc v{expected_version}, hiện tại v{actual_version}); "
            "vui lòng tải lại case và thử lại."
        )


class CSCaseStore:
    """Kho lưu bền trạng thái case CSKH trong SQLite, sống sót qua khởi động lại."""

    _LOCKS_GUARD = threading.Lock()
    _CASE_LOCKS: dict[tuple[str, str], threading.RLock] = {}

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.executescript(_SCHEMA_SQL)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(cs_cases)").fetchall()}
            if "version" not in cols:
                conn.execute("ALTER TABLE cs_cases ADD COLUMN version INTEGER NOT NULL DEFAULT 1")

    @contextmanager
    def case_lock(self, key: str):
        """Khoá tuần tự theo từng case/thread trong cùng tiến trình để tránh ghi đè đồng thời."""
        lock_key = (str(self.db_path.resolve()), key)
        with self._LOCKS_GUARD:
            lock = self._CASE_LOCKS.get(lock_key)
            if lock is None:
                lock = threading.RLock()
                self._CASE_LOCKS[lock_key] = lock
        with lock:
            yield

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def save(self, state: CSCaseState, *, expected_version: int | None = None) -> CSCaseState:
        payload = state.model_dump_json()
        cust_id = str(state.customer.get("customer_id") or "") or None
        cust_email = str(state.customer.get("email") or "")
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT version FROM cs_cases WHERE case_id = ?", (state.case_id,)).fetchone()
            if current is None:
                if expected_version is not None and expected_version != 0:
                    raise CaseVersionConflictError(state.case_id, expected_version, 0)
                conn.execute(
                    """
                    INSERT INTO cs_cases (
                        case_id, thread_id, customer_id, customer_email, category,
                        status, response_deadline, state_json, version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        state.case_id,
                        state.thread_id,
                        cust_id,
                        cust_email,
                        state.category,
                        state.status,
                        state.response_deadline,
                        payload,
                        state.created_at,
                        state.updated_at,
                    ),
                )
            else:
                actual_version = int(current["version"])
                if expected_version is not None and actual_version != expected_version:
                    raise CaseVersionConflictError(state.case_id, expected_version, actual_version)
                cur = conn.execute(
                    """
                    UPDATE cs_cases SET
                        thread_id=?,
                        customer_id=?,
                        customer_email=?,
                        category=?,
                        status=?,
                        response_deadline=?,
                        state_json=?,
                        version=version + 1,
                        updated_at=?
                    WHERE case_id=? AND version=?
                    """,
                    (
                        state.thread_id,
                        cust_id,
                        cust_email,
                        state.category,
                        state.status,
                        state.response_deadline,
                        payload,
                        state.updated_at,
                        state.case_id,
                        actual_version,
                    ),
                )
                if cur.rowcount != 1:
                    raise CaseVersionConflictError(state.case_id, expected_version or actual_version, actual_version)
            for turn in state.history:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cs_turns (case_id, turn_no, payload_json, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (state.case_id, turn.turn_no, turn.model_dump_json(), turn.timestamp),
                )
        return state

    def get_with_version(self, case_id: str) -> tuple[CSCaseState, int] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT state_json, version FROM cs_cases WHERE case_id = ?", (case_id,)).fetchone()
        return (CSCaseState.model_validate_json(row["state_json"]), int(row["version"])) if row else None

    def get_by_thread_with_version(self, thread_id: str) -> tuple[CSCaseState, int] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT state_json, version FROM cs_cases WHERE thread_id = ?", (thread_id,)).fetchone()
        return (CSCaseState.model_validate_json(row["state_json"]), int(row["version"])) if row else None

    def get(self, case_id: str) -> CSCaseState | None:
        loaded = self.get_with_version(case_id)
        return loaded[0] if loaded else None

    def get_by_thread(self, thread_id: str) -> CSCaseState | None:
        loaded = self.get_by_thread_with_version(thread_id)
        return loaded[0] if loaded else None

    def list_cases(self, *, status: str | None = None, limit: int = 50) -> list[CSCaseState]:
        sql = "SELECT state_json FROM cs_cases"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [CSCaseState.model_validate_json(r["state_json"]) for r in rows]


class CSContextCompactor:
    """Nén hội thoại CSKH dài qua `ContextCompactor`, luôn ghim cam kết và hạn phản hồi."""

    def __init__(
        self,
        archive_dir: Path | str | None = None,
        *,
        compact_after_turns: int = 6,
        threshold_tokens: int = 2400,
        keep_recent_groups: int = 2,
    ) -> None:
        root = Path(archive_dir) if archive_dir is not None else Path(tempfile.gettempdir()) / "gomoc-cs-archive"
        self.archive = ToolOutputArchive(root)
        self.compact_after_turns = compact_after_turns
        self.config = CompactionConfig(
            threshold_tokens=threshold_tokens,
            keep_recent_groups=keep_recent_groups,
            prune_min_chars=800,
        )

    @staticmethod
    def _build_pinned_constraints(state: CSCaseState) -> dict[str, Any]:
        """Các ràng buộc bất biến không bao giờ được mất khi nén ngữ cảnh."""
        return {
            "case_id": state.case_id,
            "customer": state.customer,
            "category": state.category,
            "status": state.status,
            "response_deadline": state.response_deadline,
            "commitments": [
                {
                    "code": c.code,
                    "description": c.description,
                    "policy_ref": c.policy_ref,
                    "status": c.status,
                }
                for c in state.commitments
            ],
            "handoffs": [
                {
                    "department": h.target_department,
                    "action": h.action,
                    "status": h.status,
                    "reason": h.reason,
                }
                for h in state.handoffs
            ],
        }

    @staticmethod
    def _to_messages(state: CSCaseState) -> list[Message]:
        """Chuyển lịch sử `CSTurnRecord` thành cặp assistant/tool chuẩn cho `ContextCompactor`."""
        messages: list[Message] = [
            Message(
                role="user",
                content=(
                    f"Handle CS case {state.case_id} ({state.category}), "
                    f"deadline {state.response_deadline}, commitments={len(state.commitments)}."
                ),
            )
        ]
        pending_inbound: list[str] = []
        for turn in state.history:
            if turn.direction == "inbound":
                pending_inbound.append(f"[Turn {turn.turn_no} {turn.timestamp}] {turn.content}")
                continue
            call_id = f"cs_turn_{turn.turn_no}"
            inbound_text = "\n".join(pending_inbound) if pending_inbound else turn.summary
            pending_inbound.clear()
            messages.append(
                Message(
                    role="assistant",
                    content=f"Processing turn {turn.turn_no}: {inbound_text}",
                    tool_calls=[
                        ToolCall(
                            id=call_id,
                            name="cs_inbox.draft_reply",
                            args={"case_id": state.case_id, "turn": turn.turn_no},
                        )
                    ],
                )
            )
            tool_payload = {
                "status": "ok",
                "data": {
                    "turn_no": turn.turn_no,
                    "draft_summary": turn.summary,
                    "reply": turn.content,
                    "commitments_added": turn.commitments_added,
                    "handoffs": turn.handoff_departments,
                    "citations": turn.citations,
                    "deadline": state.response_deadline,
                },
            }
            messages.append(
                Message(
                    role="tool",
                    tool_call_id=call_id,
                    name="cs_inbox.draft_reply",
                    content=json.dumps(tool_payload, ensure_ascii=False),
                )
            )
        return messages

    def maybe_compact(
        self,
        state: CSCaseState,
        *,
        run_id: str,
        tracer: Tracer | None = None,
        force: bool = False,
    ) -> CompactionEvent | None:
        """Nén khi số lượt `CSTurnRecord` đạt ngưỡng (hoặc `force=True`), bảo toàn 100% cam kết & hạn chót."""
        inbound_turns = sum(1 for t in state.history if t.direction == "inbound")
        messages = self._to_messages(state)
        loop_state = SimpleNamespace(
            run_id=run_id,
            task=f"CSKH case {state.case_id} ({state.category}) — deadline {state.response_deadline}",
            constraints=self._build_pinned_constraints(state),
            messages=messages,
            observations=[t.turn_no for t in state.history if t.direction == "outbound_draft"],
        )
        compactor = ContextCompactor(
            self.archive,
            self.config,
            milestone=(lambda _s: inbound_turns >= self.compact_after_turns),
            tracer=tracer,
            agent="cs",
        )
        reason = "milestone" if (force or inbound_turns >= self.compact_after_turns) else "threshold"
        event = (
            compactor.compact(loop_state, reason=reason)
            if (force or inbound_turns >= self.compact_after_turns)
            else compactor.maybe_compact(loop_state)
        )
        if event is None:
            return None

        # Ghim lại danh sách cam kết & hạn chót ở dạng có cấu trúc cùng checkpoint markdown.
        checkpoint_msg = next((m.content for m in loop_state.messages if m.role == "user"), "")
        pinned_lines = (
            "\n".join(f"- {c.code} {c.policy_ref}: {c.description}" for c in state.commitments) or "- (chưa có cam kết)"
        )
        handoff_lines = (
            "\n".join(f"- {h.target_department} ({h.status}): {h.reason}" for h in state.handoffs)
            or "- (chưa chuyển phòng ban)"
        )
        state.compaction_count += 1
        state.compaction_checkpoint = (
            f"{checkpoint_msg}\n"
            f"### Pinned CS Commitments\n{pinned_lines}\n"
            f"### Pinned Response Deadline\n{state.response_deadline}\n"
            f"### Pinned Handoffs\n{handoff_lines}"
        ).strip()
        return event
