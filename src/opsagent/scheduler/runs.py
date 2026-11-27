"""Trạng thái từng lần chạy báo cáo: `job_runs` và `job_deliveries` (spec UC-06 §4, §6 K5).

`job_runs` là **nguồn sự thật** cho "kỳ này đã gửi chưa", không suy từ checkpoint. Ba cơ chế:
- Khoá `idempotency_key = job_id:period` (UNIQUE): kích hoạt lặp cùng kỳ chỉ có một lần chạy.
- Khoá thuê `lease_until`: chỉ tiến trình giữ khoá còn hạn được chạy hoặc resume; tiến trình thứ hai gặp
  khoá còn hạn thì thoát, gặp khoá hết hạn (tiến trình trước chết) mới được tiếp quản.
- `job_deliveries`: mỗi người nhận một dòng. Ghi `sending` **trước** khi gửi và `sent` sau khi gửi; gặp `sending`
  lúc resume nghĩa là không biết tin đã đi chưa, nên dừng chứ không gửi lại mù quáng.

Mọi chuyển trạng thái chạy trong `BEGIN IMMEDIATE`, nên hai tiến trình tranh nhau cũng chỉ một bên thắng.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_runs (
    idempotency_key TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    job_id TEXT NOT NULL,
    period TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('running','sent','failed','skipped_misfire')),
    lease_until TEXT,
    sections_done TEXT NOT NULL DEFAULT '[]',
    scheduled_for TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS job_deliveries (
    dedupe_key TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
    user_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent'))
);
"""

ClaimOutcome = Literal["new", "resume", "duplicate", "locked", "failed_before"]
DeliveryStart = Literal["go", "sent", "unknown"]


@dataclass(frozen=True)
class Claim:
    outcome: ClaimOutcome
    run_id: str | None = None
    status: str | None = None  # trạng thái hiện có của kỳ khi không được chạy


@dataclass(frozen=True)
class JobRun:
    idempotency_key: str
    run_id: str
    job_id: str
    period: str
    status: str
    lease_until: datetime | None
    sections_done: list[str]
    scheduled_for: datetime
    started_at: datetime
    finished_at: datetime | None
    error: str | None


def idempotency_key(job_id: str, period: str) -> str:
    return f"{job_id}:{period}"


def dedupe_key(job_id: str, period: str, user_id: str) -> str:
    return f"{job_id}:{period}:{user_id}"


_COLUMNS = (
    "idempotency_key, run_id, job_id, period, status, lease_until, sections_done, "
    "scheduled_for, started_at, finished_at, error"
)


def _to_run(row: tuple) -> JobRun:
    def dt(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

    return JobRun(
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        dt(row[5]),
        json.loads(row[6]),
        dt(row[7]),
        dt(row[8]),
        dt(row[9]),
        row[10],
    )


class RunStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        with self._db():
            pass

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10, isolation_level=None)) as conn:
            conn.executescript(_SCHEMA)
            yield conn

    @contextmanager
    def _txn(self) -> Iterator[sqlite3.Connection]:
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ---- lần chạy ----

    def get(self, job_id: str, period: str) -> JobRun | None:
        with self._db() as db:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM job_runs WHERE idempotency_key=?", (idempotency_key(job_id, period),)
            ).fetchone()
        return _to_run(row) if row else None

    def list_runs(self, job_id: str, limit: int = 10) -> list[JobRun]:
        """Các lần chạy của một job, mới nhất trước (cho trang quản lý job)."""
        with self._db() as db:
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM job_runs WHERE job_id=? ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        return [_to_run(r) for r in rows]

    def get_by_run_id(self, run_id: str) -> JobRun | None:
        with self._db() as db:
            row = db.execute(f"SELECT {_COLUMNS} FROM job_runs WHERE run_id=?", (run_id,)).fetchone()
        return _to_run(row) if row else None

    def claim(
        self, job_id: str, period: str, scheduled_for: datetime, now: datetime, lease: timedelta, *, retry_failed=False
    ) -> Claim:
        """Xin quyền chạy kỳ `job_id:period`. Chỉ `new` và `resume` được phép chạy; còn lại phải thoát."""
        key = idempotency_key(job_id, period)
        with self._txn() as db:
            row = db.execute(
                "SELECT run_id, status, lease_until FROM job_runs WHERE idempotency_key=?", (key,)
            ).fetchone()
            if row is None:
                run_id = f"run_{uuid4().hex[:12]}"
                db.execute(
                    "INSERT INTO job_runs (idempotency_key, run_id, job_id, period, status, lease_until, "
                    "scheduled_for, started_at) VALUES (?,?,?,?,'running',?,?,?)",
                    (
                        key,
                        run_id,
                        job_id,
                        period,
                        (now + lease).isoformat(),
                        scheduled_for.isoformat(),
                        now.isoformat(),
                    ),
                )
                return Claim("new", run_id)
            run_id, status, lease_until = row
            if status in ("sent", "skipped_misfire"):
                return Claim("duplicate", run_id, status)
            if status == "failed" and not retry_failed:
                return Claim("failed_before", run_id, status)
            if status == "running" and lease_until and datetime.fromisoformat(lease_until) > now:
                return Claim("locked", run_id, status)
            db.execute(
                "UPDATE job_runs SET status='running', lease_until=?, finished_at=NULL, error=NULL WHERE run_id=?",
                ((now + lease).isoformat(), run_id),
            )
            return Claim("resume", run_id)

    def record_skip(self, job_id: str, period: str, scheduled_for: datetime, now: datetime, reason: str) -> Claim:
        """Ghi kỳ bị bỏ lỡ (`skipped_misfire`) để lần kích hoạt sau không chạy dồn."""
        key = idempotency_key(job_id, period)
        with self._txn() as db:
            if db.execute("SELECT 1 FROM job_runs WHERE idempotency_key=?", (key,)).fetchone():
                return Claim("duplicate")
            run_id = f"run_{uuid4().hex[:12]}"
            db.execute(
                "INSERT INTO job_runs (idempotency_key, run_id, job_id, period, status, lease_until, scheduled_for, "
                "started_at, finished_at, error) VALUES (?,?,?,?,'skipped_misfire',NULL,?,?,?,?)",
                (key, run_id, job_id, period, scheduled_for.isoformat(), now.isoformat(), now.isoformat(), reason),
            )
            return Claim("new", run_id, "skipped_misfire")

    def renew(self, run_id: str, now: datetime, lease: timedelta) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE job_runs SET lease_until=? WHERE run_id=? AND status='running'",
                ((now + lease).isoformat(), run_id),
            )

    def release(self, run_id: str, now: datetime) -> None:
        """Nhả khoá khi tiến trình thoát có kiểm soát giữa chừng, để resume ngay được mà không chờ hết hạn."""
        with self._db() as db:
            db.execute(
                "UPDATE job_runs SET lease_until=? WHERE run_id=? AND status='running'", (now.isoformat(), run_id)
            )

    def add_section(self, run_id: str, metric: str) -> None:
        with self._txn() as db:
            row = db.execute("SELECT sections_done FROM job_runs WHERE run_id=?", (run_id,)).fetchone()
            done = json.loads(row[0])
            if metric not in done:
                db.execute("UPDATE job_runs SET sections_done=? WHERE run_id=?", (json.dumps([*done, metric]), run_id))

    def finish(self, run_id: str, status: Literal["sent", "failed"], now: datetime, error: str | None = None) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE job_runs SET status=?, lease_until=NULL, finished_at=?, error=? WHERE run_id=?",
                (status, now.isoformat(), error, run_id),
            )

    # ---- gửi từng người ----

    def begin_delivery(self, job_id: str, period: str, user_id: str) -> DeliveryStart:
        """Ghi `sending` trước khi gửi. `sent` = đã gửi rồi; `unknown` = đang dở, không biết tin đã đi chưa."""
        key, run_key = dedupe_key(job_id, period, user_id), idempotency_key(job_id, period)
        with self._txn() as db:
            row = db.execute("SELECT status FROM job_deliveries WHERE dedupe_key=?", (key,)).fetchone()
            if row and row[0] == "sent":
                return "sent"
            if row and row[0] == "sending":
                return "unknown"
            db.execute(
                "INSERT OR REPLACE INTO job_deliveries (dedupe_key, idempotency_key, user_id, status) "
                "VALUES (?,?,?,'sending')",
                (key, run_key, user_id),
            )
            return "go"

    def set_delivery(self, job_id: str, period: str, user_id: str, status: Literal["pending", "sent"]) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE job_deliveries SET status=? WHERE dedupe_key=?", (status, dedupe_key(job_id, period, user_id))
            )

    def deliveries(self, job_id: str, period: str) -> dict[str, str]:
        with self._db() as db:
            rows = db.execute(
                "SELECT user_id, status FROM job_deliveries WHERE idempotency_key=? ORDER BY rowid",
                (idempotency_key(job_id, period),),
            ).fetchall()
        return dict(rows)
