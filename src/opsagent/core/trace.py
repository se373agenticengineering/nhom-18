"""Trace JSONL theo run_id (contracts §7).

Mỗi span ghi 1 dòng vào `traces/<yyyy-mm-dd>/<run_id>.jsonl` khi span kết thúc.
Thư mục gốc đổi được qua biến môi trường `OPSAGENT_TRACE_DIR`.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opsagent.core.checkpointer import resolve_postgres_url
from opsagent.core.schemas import VN_TZ

log = logging.getLogger(__name__)

KINDS = ("node", "llm", "tool", "mcp", "skill", "policy", "approval", "error")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
# Khoá bị che trong input/output: trace nằm trên đĩa, không được vượt phân quyền (UC-09).
# `str(exc)` của lỗi không lọc được theo khoá; tool không nên đưa dữ liệu nhạy cảm vào message lỗi.
REDACT_KEYS = ("password", "token", "api_key", "secret", "salary")
REDACTED = "***"


def check_run_id(run_id: str) -> str:
    if not RUN_ID_RE.fullmatch(run_id):
        raise ValueError(f"run_id không hợp lệ: {run_id!r}, chỉ gồm chữ, số, '_' và '-'")
    return run_id


def check_kind(kind: str | None) -> None:
    if kind is not None and kind not in KINDS:
        raise ValueError(f"kind không hợp lệ: {kind!r}, chọn một trong {KINDS}")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: REDACTED if isinstance(k, str) and k.lower() in REDACT_KEYS else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


def trace_root() -> Path:
    return Path(os.environ.get("OPSAGENT_TRACE_DIR", "traces"))


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def trace_day(ts: str | None = None) -> str:
    """Chuẩn hoá ngày `YYYY-MM-DD` theo múi giờ Việt Nam (`Asia/Ho_Chi_Minh`) cho cả JSONL và Neon."""
    if ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(VN_TZ).date().isoformat()
        except ValueError:
            if len(ts) >= 10:
                return ts[:10]
    return datetime.now(VN_TZ).date().isoformat()


class Span:
    """Dữ liệu của một span đang mở; gọi set_* trước khi thoát `with`."""

    def __init__(self, record: dict[str, Any]):
        self.record = record

    @property
    def span_id(self) -> str:
        return self.record["span_id"]

    def set_output(self, output: Any) -> None:
        self.record["output"] = output

    def set_usage(self, tokens_in: int, tokens_out: int, cost_usd: float | None = None) -> None:
        self.record["tokens_in"] = tokens_in
        self.record["tokens_out"] = tokens_out
        self.record["cost_usd"] = cost_usd


_WRITE_LOCK = threading.Lock()
_CLOUD_LOCK = threading.Lock()
_CLOUD_POOLS: dict[str, Any] = {}
_CLOUD_READY: set[str] = set()
_CLOUD_BACKOFF_UNTIL: dict[str, float] = {}

CLOUD_POOL_TIMEOUT_S = 3.0
CLOUD_CONNECT_TIMEOUT_S = 3
CLOUD_ERROR_COOLDOWN_S = 60.0
CLOUD_QUEUE_MAXSIZE = 1024

_CLOUD_QUEUE: queue.Queue[tuple[dict[str, Any], str]] = queue.Queue(maxsize=CLOUD_QUEUE_MAXSIZE)
_CLOUD_WORKER: threading.Thread | None = None

_TRACE_DDL = """
CREATE TABLE IF NOT EXISTS trace_spans (
    span_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    day TEXT NOT NULL,
    ts TEXT NOT NULL,
    parent_span_id TEXT,
    kind TEXT,
    name TEXT,
    agent TEXT,
    user_id TEXT,
    role TEXT,
    department TEXT,
    duration_ms INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    cost_usd DOUBLE PRECISION,
    record_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trace_spans_run_id ON trace_spans (run_id);
CREATE INDEX IF NOT EXISTS idx_trace_spans_day ON trace_spans (day, ts);
"""


def _resolve_cloud_url(
    root: Path | str | None,
    postgres_url: str | None = None,
    cloud: bool | None = None,
) -> str:
    """Trả về URL Neon PostgreSQL khi bật cloud DB; giữ test dùng `root=tmp_path` cô lập cục bộ."""
    if postgres_url is not None:
        return postgres_url.strip()
    if cloud is False:
        return ""
    if cloud is True or root is None:
        return resolve_postgres_url()
    return ""


def _cloud_in_cooldown(pg_url: str) -> bool:
    with _CLOUD_LOCK:
        until = _CLOUD_BACKOFF_UNTIL.get(pg_url, 0.0)
    return until > time.monotonic()


def _mark_cloud_error(pg_url: str) -> None:
    with _CLOUD_LOCK:
        _CLOUD_BACKOFF_UNTIL[pg_url] = time.monotonic() + CLOUD_ERROR_COOLDOWN_S


def _clear_cloud_error(pg_url: str) -> None:
    with _CLOUD_LOCK:
        _CLOUD_BACKOFF_UNTIL.pop(pg_url, None)


def _get_cloud_pool(pg_url: str) -> Any:
    with _CLOUD_LOCK:
        pool = _CLOUD_POOLS.get(pg_url)
        if pool is None:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            pool = ConnectionPool(
                pg_url,
                min_size=0,
                max_size=4,
                timeout=CLOUD_POOL_TIMEOUT_S,
                max_idle=120.0,
                max_lifetime=240.0,
                check=ConnectionPool.check_connection,
                kwargs={
                    "autocommit": True,
                    "connect_timeout": CLOUD_CONNECT_TIMEOUT_S,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                    "keepalives": 1,
                    "keepalives_idle": 30,
                    "keepalives_interval": 10,
                    "keepalives_count": 3,
                },
                open=True,
            )
            _CLOUD_POOLS[pg_url] = pool
        ready = pg_url in _CLOUD_READY
    if not ready:
        with pool.connection(timeout=CLOUD_POOL_TIMEOUT_S) as conn:
            for stmt in (s.strip() for s in _TRACE_DDL.split(";") if s.strip()):
                conn.execute(stmt)
        with _CLOUD_LOCK:
            _CLOUD_READY.add(pg_url)
    return pool


def _write_cloud_span(record: dict[str, Any], pg_url: str) -> bool:
    """Ghi 1 span đã che bí mật vào bảng `trace_spans` trên Neon PostgreSQL (lỗi mạng không làm sập run)."""
    if _cloud_in_cooldown(pg_url):
        return False
    try:
        pool = _get_cloud_pool(pg_url)
        ts = str(record.get("ts") or datetime.now(UTC).isoformat())
        day = trace_day(ts)
        payload = json.dumps(record, ensure_ascii=False, default=str)
        with pool.connection(timeout=CLOUD_POOL_TIMEOUT_S) as conn:
            conn.execute(
                """
                INSERT INTO trace_spans (
                    span_id, run_id, day, ts, parent_span_id, kind, name, agent,
                    user_id, role, department, duration_ms, tokens_in, tokens_out, cost_usd, record_json
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s
                ) ON CONFLICT (span_id) DO NOTHING
                """,
                (
                    str(record.get("span_id") or new_id()),
                    str(record.get("run_id") or ""),
                    day,
                    ts,
                    record.get("parent_span_id"),
                    record.get("kind"),
                    record.get("name"),
                    record.get("agent"),
                    record.get("user_id"),
                    record.get("role"),
                    record.get("department"),
                    record.get("duration_ms"),
                    record.get("tokens_in"),
                    record.get("tokens_out"),
                    record.get("cost_usd"),
                    payload,
                ),
            )
        _clear_cloud_error(pg_url)
        return True
    except Exception as exc:  # noqa: BLE001
        _mark_cloud_error(pg_url)
        log.warning(
            "Không ghi được span trace lên Neon PostgreSQL (%s); tạm ngừng thử cloud %ss, giữ JSONL cục bộ.",
            exc,
            int(CLOUD_ERROR_COOLDOWN_S),
        )
        return False


def _cloud_worker_loop() -> None:
    while True:
        record, pg_url = _CLOUD_QUEUE.get()
        try:
            _write_cloud_span(record, pg_url)
        except Exception as exc:  # noqa: BLE001
            log.warning("Lỗi luồng nền ghi trace lên Neon (%s).", exc)
        finally:
            _CLOUD_QUEUE.task_done()


def _ensure_cloud_worker() -> None:
    global _CLOUD_WORKER
    with _CLOUD_LOCK:
        if _CLOUD_WORKER is None or not _CLOUD_WORKER.is_alive():
            _CLOUD_WORKER = threading.Thread(
                target=_cloud_worker_loop,
                name="opsagent-cloud-trace-writer",
                daemon=True,
            )
            _CLOUD_WORKER.start()


def _enqueue_cloud_span(record: dict[str, Any], pg_url: str) -> bool:
    """Đẩy span vào hàng đợi luồng nền để không chặn đường chạy của run."""
    if _cloud_in_cooldown(pg_url):
        return False
    _ensure_cloud_worker()
    try:
        _CLOUD_QUEUE.put_nowait((dict(record), pg_url))
        return True
    except queue.Full:
        log.warning("Hàng đợi ghi trace lên Neon đã đầy (%s); giữ bản JSONL cục bộ.", CLOUD_QUEUE_MAXSIZE)
        return False


def flush_cloud_traces(timeout: float = 5.0) -> bool:
    """Chờ hàng đợi ghi trace lên Neon rút hết trong tối đa `timeout` giây (hữu ích cho test / tắt tiến trình)."""
    deadline = time.monotonic() + max(0.0, timeout)
    with _CLOUD_QUEUE.all_tasks_done:
        while _CLOUD_QUEUE.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _CLOUD_QUEUE.all_tasks_done.wait(timeout=remaining)
    return True


atexit.register(flush_cloud_traces, 2.0)


def _read_cloud_trace(run_id: str, pg_url: str) -> list[dict[str, Any]]:
    if _cloud_in_cooldown(pg_url):
        return []
    try:
        pool = _get_cloud_pool(pg_url)
        with pool.connection(timeout=CLOUD_POOL_TIMEOUT_S) as conn:
            rows = conn.execute(
                "SELECT record_json FROM trace_spans WHERE run_id = %s ORDER BY ts",
                (run_id,),
            ).fetchall()
        _clear_cloud_error(pg_url)
        return [json.loads(r["record_json"]) for r in rows if r.get("record_json")]
    except Exception as exc:  # noqa: BLE001
        _mark_cloud_error(pg_url)
        log.warning("Không đọc được trace %s từ Neon PostgreSQL (%s); fallback về JSONL cục bộ.", run_id, exc)
        return []


def _list_cloud_day_traces(day: str, pg_url: str) -> dict[str, list[dict[str, Any]]]:
    if _cloud_in_cooldown(pg_url):
        return {}
    try:
        pool = _get_cloud_pool(pg_url)
        with pool.connection(timeout=CLOUD_POOL_TIMEOUT_S) as conn:
            rows = conn.execute(
                "SELECT run_id, record_json FROM trace_spans WHERE day = %s ORDER BY ts",
                (day,),
            ).fetchall()
        _clear_cloud_error(pg_url)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            raw = row.get("record_json")
            rid = str(row.get("run_id") or "")
            if rid and raw:
                grouped.setdefault(rid, []).append(json.loads(raw))
        return grouped
    except Exception as exc:  # noqa: BLE001
        _mark_cloud_error(pg_url)
        log.warning("Không liệt kê được trace ngày %s từ Neon PostgreSQL (%s); fallback về JSONL cục bộ.", day, exc)
        return {}


def _sort_and_dedup_spans(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for rec in records:
        sid = rec.get("span_id")
        if sid:
            if sid in seen_ids:
                continue
            seen_ids.add(sid)
        deduped.append(rec)

    by_id = {r.get("span_id"): r for r in deduped if r.get("span_id")}

    def _depth(rec: dict[str, Any]) -> int:
        depth = 0
        seen: set[str] = set()
        parent = rec.get("parent_span_id")
        while parent and parent in by_id and parent not in seen:
            seen.add(parent)
            depth += 1
            parent = by_id[parent].get("parent_span_id")
        return depth

    deduped.sort(key=lambda r: (r["ts"], _depth(r)))
    return deduped


class Tracer:
    def __init__(
        self,
        run_id: str | None = None,
        *,
        root: Path | str | None = None,
        user_id: str | None = None,
        role: str | None = None,
        department: str | None = None,
        job_id: str | None = None,
        period: str | None = None,
        postgres_url: str | None = None,
        cloud: bool | None = None,
    ):
        self.run_id = check_run_id(run_id) if run_id else new_id()
        self.root = Path(root) if root is not None else trace_root()
        self._cloud_url = _resolve_cloud_url(root, postgres_url=postgres_url, cloud=cloud)
        self._ctx = {
            "user_id": user_id,
            "role": role,
            "department": department,
            "job_id": job_id,
            "period": period,
        }
        # theo ngữ cảnh (task / luồng), để việc con chạy song song không lẫn parent_span_id
        self._stack: ContextVar[tuple[str, ...]] = ContextVar("trace_stack", default=())
        self._path: Path | None = None

    @property
    def user_id(self) -> str | None:
        return self._ctx["user_id"]

    def path_for(self, run_id: str | None = None, ts: str | None = None) -> Path:
        day = trace_day(ts)
        return self.root / day / f"{run_id or self.run_id}.jsonl"

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = self.path_for()
        return self._path

    def span(self, **record: Any) -> None:
        """Ghi ngay một span (khớp `Tracer` Protocol trong core/loop.py).

        Trường theo contracts §7; thiếu thì điền mặc định (`ts`, `span_id`, `run_id` của
        tracer, danh tính). Trường thêm như `step`, `stop_reason` được giữ nguyên.
        `ts` mặc định là lúc ghi (cuối bước), khác `timed()` dùng lúc bắt đầu.
        """
        check_kind(record.get("kind"))
        full: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "span_id": new_id(),
            "parent_span_id": None,
            **self._ctx,
            **record,
        }
        check_run_id(full["run_id"])
        for key in ("input", "output"):
            if key in full:
                full[key] = redact(full[key])
        self._write(full)

    @contextmanager
    def timed(
        self,
        kind: str,
        name: str,
        *,
        agent: str | None = None,
        input: Any = None,
        skill: dict[str, str] | None = None,
        run_id: str | None = None,
        user_id: str | None = None,
    ) -> Iterator[Span]:
        """Span đo thời gian: tự gắn `parent_span_id` khi lồng nhau, ghi khi thoát `with`.

        `ts` là lúc bắt đầu (`span()` gọi thẳng dùng lúc ghi), nên `read_trace` sắp theo thời
        điểm bắt đầu với span đo giờ và theo thời điểm ghi với span ghi thẳng.
        `run_id` / `user_id` ghi đè giá trị của tracer khi nhiều run dùng chung một tracer.
        """
        check_kind(kind)
        stack = self._stack.get()
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "span_id": new_id(),
            "parent_span_id": stack[-1] if stack else None,
            "kind": kind,
            "name": name,
            "agent": agent,
            "input": input,
            "output": None,
            "duration_ms": 0,
            "tokens_in": None,
            "tokens_out": None,
            "cost_usd": None,
            "skill": skill,
        }
        if run_id is not None:
            record["run_id"] = check_run_id(run_id)
        if user_id is not None:
            record["user_id"] = user_id
        span = Span(record)
        token = self._stack.set((*stack, record["span_id"]))
        start = time.perf_counter()
        try:
            yield span
        except Exception as exc:
            record["output"] = {"error": f"{type(exc).__name__}: {exc}"}
            raise
        finally:
            self._stack.reset(token)
            record["duration_ms"] = round((time.perf_counter() - start) * 1000)
            self.span(**record)

    def _write(self, record: dict[str, Any]) -> None:
        path = self.path_for(record["run_id"], record["ts"])
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        # subtask song song chạy ở nhiều luồng: mỗi span ghi bằng đúng một lệnh ghi O_APPEND, không qua
        # bộ đệm văn bản (trên Windows ghi văn bản có lúc làm lệch dòng, để lại mảnh đuôi dòng trước)
        with _WRITE_LOCK:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        if self._cloud_url:
            _enqueue_cloud_span(record, self._cloud_url)


def read_trace(
    run_id: str,
    root: Path | str | None = None,
    *,
    postgres_url: str | None = None,
    cloud: bool | None = None,
) -> list[dict[str, Any]]:
    """Toàn bộ span của một run_id (hợp nhất JSONL cục bộ và Neon PostgreSQL nếu bật cloud)."""
    check_run_id(run_id)
    base = Path(root) if root is not None else trace_root()
    records: list[dict[str, Any]] = []
    for path in sorted(base.glob(f"*/{run_id}.jsonl")):
        with path.open(encoding="utf-8") as f:
            records.extend(json.loads(line) for line in f if line.strip())
    pg_url = _resolve_cloud_url(root, postgres_url=postgres_url, cloud=cloud)
    if pg_url:
        records.extend(_read_cloud_trace(run_id, pg_url))
    return _sort_and_dedup_spans(records)


def local_trace_ids(root: Path | str | None = None) -> set[str] | None:
    """`run_id` có file trace; `None` khi trace còn nằm ở cloud nên không biết chắc."""
    if _resolve_cloud_url(root):
        return None
    base = Path(root) if root is not None else trace_root()
    return {path.stem for path in base.glob("*/*.jsonl")}


def list_day_traces(
    day: str,
    root: Path | str | None = None,
    *,
    postgres_url: str | None = None,
    cloud: bool | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Liệt kê toàn bộ run và span trong một ngày `YYYY-MM-DD` (hợp nhất JSONL cục bộ và Neon)."""
    base = Path(root) if root is not None else trace_root()
    folder = base / day
    grouped: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        spans = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if spans:
            grouped[path.stem] = spans
    pg_url = _resolve_cloud_url(root, postgres_url=postgres_url, cloud=cloud)
    if pg_url:
        for rid, spans in _list_cloud_day_traces(day, pg_url).items():
            grouped.setdefault(rid, []).extend(spans)
    return {rid: _sort_and_dedup_spans(spans) for rid, spans in grouped.items() if spans}
