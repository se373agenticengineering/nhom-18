"""Lưu trữ SQLite cho UC-06 phần tạo job: `scheduled_jobs`, `confirmations` và hàng đợi `approvals`.

- `var/scheduler.db`: bảng `scheduled_jobs` (nguồn sự thật về job; APScheduler jobstore nằm cùng file nhưng
  chỉ giữ lịch kích hoạt) và `confirmations` (bản nháp đã đọc lại cho người dùng, chờ họ bấm đồng ý).
- `var/approvals.db`: `ApprovalRequest` (contracts §5), dùng chung với UC-03/04 và UC-09.

Mọi thay đổi đếm-rồi-ghi chạy trong `BEGIN IMMEDIATE` để hai yêu cầu song song không cùng vượt giới hạn số job.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from opsagent.core.schemas import ApprovalRequest, ScheduledJob

_JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    job_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    status TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_jobs_owner ON scheduled_jobs(owner_id);
CREATE TABLE IF NOT EXISTS confirmations (
    confirmation_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
"""

_APPROVALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    approver_user_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    decision_note TEXT
);
"""


@contextmanager
def _connect(path: Path, schema: str) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as conn:
        conn.executescript(schema)
        yield conn


@contextmanager
def _write_txn(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


class JobStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        with _connect(self.path, _JOBS_SCHEMA):
            pass

    def _db(self):
        return _connect(self.path, _JOBS_SCHEMA)

    def count_for(self, owner_id: str) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) FROM scheduled_jobs WHERE owner_id=?", (owner_id,)).fetchone()[0]

    def add_checked(self, job: ScheduledJob, max_jobs: int, now: datetime) -> bool:
        """Thêm job nếu chủ job còn dưới `max_jobs`; đếm và ghi trong cùng một giao dịch. False = đã đủ."""
        with self._db() as db, _write_txn(db):
            used = db.execute("SELECT COUNT(*) FROM scheduled_jobs WHERE owner_id=?", (job.owner.user_id,)).fetchone()[
                0
            ]
            if used >= max_jobs:
                return False
            db.execute(
                "INSERT INTO scheduled_jobs VALUES (?,?,?,?,?)",
                (job.job_id, job.owner.user_id, job.status, job.model_dump_json(), now.isoformat()),
            )
        return True

    def get(self, job_id: str) -> ScheduledJob | None:
        with self._db() as db:
            row = db.execute("SELECT body FROM scheduled_jobs WHERE job_id=?", (job_id,)).fetchone()
        return ScheduledJob.model_validate_json(row[0]) if row else None

    def list(self, owner_id: str | None = None, status: str | None = None) -> list[ScheduledJob]:
        sql, args = "SELECT body FROM scheduled_jobs WHERE 1=1", []
        for column, value in (("owner_id", owner_id), ("status", status)):
            if value is not None:
                sql += f" AND {column}=?"
                args.append(value)
        with self._db() as db:
            return [ScheduledJob.model_validate_json(r[0]) for r in db.execute(sql + " ORDER BY created_at", args)]

    def set_status(self, job_id: str, status: str) -> ScheduledJob | None:
        job = self.get(job_id)
        if job is None:
            return None
        job = job.model_copy(update={"status": status})
        with self._db() as db:
            db.execute(
                "UPDATE scheduled_jobs SET status=?, body=? WHERE job_id=?", (status, job.model_dump_json(), job_id)
            )
        return job

    def delete(self, job_id: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM scheduled_jobs WHERE job_id=?", (job_id,)).rowcount > 0

    def add_confirmation(self, confirmation_id: str, owner_id: str, body: dict[str, Any], now: datetime) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO confirmations VALUES (?,?,?,'pending',?)",
                (confirmation_id, owner_id, json.dumps(body, ensure_ascii=False, default=str), now.isoformat()),
            )

    def take_confirmation(
        self, confirmation_id: str, owner_id: str, new_status: str
    ) -> tuple[dict[str, Any], datetime] | None:
        """Lấy bản nháp đang chờ của đúng chủ và đổi trạng thái nguyên tử; mỗi bản chỉ dùng được một lần.

        Trả (nội dung, thời điểm tạo), hoặc None nếu không có, không phải của `owner_id`, hoặc đã dùng rồi.
        """
        with self._db() as db, _write_txn(db):
            row = db.execute(
                "SELECT body, created_at FROM confirmations "
                "WHERE confirmation_id=? AND owner_id=? AND status='pending'",
                (confirmation_id, owner_id),
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE confirmations SET status=? WHERE confirmation_id=?", (new_status, confirmation_id))
        return json.loads(row[0]), datetime.fromisoformat(row[1])


class ApprovalStore:
    """Hàng đợi `ApprovalRequest` dùng chung với `scripts/seed.py` (11 cột) và tương thích ngược bảng `body` cũ."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        with _connect(self.path, _APPROVALS_SCHEMA):
            pass

    def _db(self):
        return _connect(self.path, _APPROVALS_SCHEMA)

    @staticmethod
    def _columns(conn: sqlite3.Connection) -> set[str]:
        return {str(r[1]) for r in conn.execute("PRAGMA table_info(approvals)").fetchall()}

    @staticmethod
    def _row_to_approval(row: sqlite3.Row, cols: set[str]) -> ApprovalRequest:
        if "body" in cols and "payload_json" not in cols:
            return ApprovalRequest.model_validate_json(row["body"])
        raw_payload = row["payload_json"] if "payload_json" in cols else "{}"
        try:
            payload = json.loads(raw_payload) if isinstance(raw_payload, str) else dict(raw_payload or {})
        except json.JSONDecodeError:
            payload = {}
        return ApprovalRequest(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            kind=row["kind"],
            title=row["title"],
            payload=payload,
            requested_by=row["requested_by"],
            approver_user_id=row["approver_user_id"],
            status=row["status"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            decision_note=row["decision_note"],
        )

    def add(self, approval: ApprovalRequest) -> None:
        with self._db() as db:
            cols = self._columns(db)
            if "payload_json" in cols:
                db.execute(
                    "INSERT INTO approvals "
                    "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
                    "status, created_at, decided_at, decision_note) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        approval.approval_id,
                        approval.run_id,
                        approval.kind,
                        approval.title,
                        json.dumps(approval.payload, ensure_ascii=False, default=str),
                        approval.requested_by,
                        approval.approver_user_id,
                        approval.status,
                        approval.created_at.isoformat(),
                        approval.decided_at.isoformat() if approval.decided_at else None,
                        approval.decision_note,
                    ),
                )
            else:
                db.execute(
                    "INSERT INTO approvals (approval_id, kind, requested_by, approver_user_id, status, body) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        approval.approval_id,
                        approval.kind,
                        approval.requested_by,
                        approval.approver_user_id,
                        approval.status,
                        approval.model_dump_json(),
                    ),
                )

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            cols = self._columns(db)
            row = db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        return self._row_to_approval(row, cols) if row else None

    def list(self, kind: str | None = None) -> list[ApprovalRequest]:
        with self._db() as db:
            db.row_factory = sqlite3.Row
            cols = self._columns(db)
            rows = db.execute(
                "SELECT * FROM approvals" + (" WHERE kind=?" if kind else "") + " ORDER BY rowid",
                (kind,) if kind else (),
            ).fetchall()
        return [self._row_to_approval(r, cols) for r in rows]

    def reassign_pending(self, approval_id: str, old_approver: str, new_approver: str) -> bool:
        """Đổi người duyệt nếu phiếu vẫn đang chờ và người duyệt cũ chưa thay đổi."""
        with self._db() as db, _write_txn(db):
            db.row_factory = sqlite3.Row
            cols = self._columns(db)
            row = db.execute(
                "SELECT * FROM approvals WHERE approval_id=? AND approver_user_id=? AND status='pending_approval'",
                (approval_id, old_approver),
            ).fetchone()
            if row is None:
                return False
            if "body" in cols and "payload_json" not in cols:
                current = self._row_to_approval(row, cols).model_copy(update={"approver_user_id": new_approver})
                db.execute(
                    "UPDATE approvals SET approver_user_id=?, body=? WHERE approval_id=?",
                    (new_approver, current.model_dump_json(), approval_id),
                )
            else:
                db.execute("UPDATE approvals SET approver_user_id=? WHERE approval_id=?", (new_approver, approval_id))
            return True

    def decide(self, approval_id: str, status: str, decided_at: datetime, note: str | None) -> ApprovalRequest | None:
        """Đổi trạng thái nếu phiếu còn `pending_approval`; đã quyết rồi thì None (không quyết lần hai)."""
        with self._db() as db, _write_txn(db):
            db.row_factory = sqlite3.Row
            cols = self._columns(db)
            row = db.execute(
                "SELECT * FROM approvals WHERE approval_id=? AND status='pending_approval'", (approval_id,)
            ).fetchone()
            if row is None:
                return None
            approval = self._row_to_approval(row, cols).model_copy(
                update={"status": status, "decided_at": decided_at, "decision_note": note}
            )
            if "payload_json" in cols:
                db.execute(
                    "UPDATE approvals SET status=?, decided_at=?, decision_note=? WHERE approval_id=?",
                    (status, decided_at.isoformat(), note, approval_id),
                )
            else:
                db.execute(
                    "UPDATE approvals SET status=?, body=? WHERE approval_id=?",
                    (status, approval.model_dump_json(), approval_id),
                )
        return approval
