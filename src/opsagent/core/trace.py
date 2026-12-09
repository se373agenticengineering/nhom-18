"""Trace JSONL theo run_id (contracts §7).

Mỗi span ghi 1 dòng vào `traces/<yyyy-mm-dd>/<run_id>.jsonl` khi span kết thúc.
Thư mục gốc đổi được qua biến môi trường `OPSAGENT_TRACE_DIR`.
"""

from __future__ import annotations

import json
import os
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
    ):
        self.run_id = check_run_id(run_id) if run_id else new_id()
        self.root = Path(root) if root is not None else trace_root()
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
        day = (ts or datetime.now(UTC).isoformat())[:10]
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


def read_trace(run_id: str, root: Path | str | None = None) -> list[dict[str, Any]]:
    """Toàn bộ span của một run_id, theo thứ tự thời gian bắt đầu."""
    check_run_id(run_id)
    base = Path(root) if root is not None else trace_root()
    records: list[dict[str, Any]] = []
    for path in sorted(base.glob(f"*/{run_id}.jsonl")):
        with path.open(encoding="utf-8") as f:
            records.extend(json.loads(line) for line in f if line.strip())
    # span cha ghi sau con (ghi khi kết thúc), nên sắp lại theo ts bắt đầu; khi trùng ts (độ phân giải đồng hồ
    # trên Windows), span có độ sâu lồng nhau nhỏ hơn (cha) luôn đứng trước con
    by_id = {r.get("span_id"): r for r in records if r.get("span_id")}

    def _depth(rec: dict[str, Any]) -> int:
        depth = 0
        seen: set[str] = set()
        parent = rec.get("parent_span_id")
        while parent and parent in by_id and parent not in seen:
            seen.add(parent)
            depth += 1
            parent = by_id[parent].get("parent_span_id")
        return depth

    records.sort(key=lambda r: (r["ts"], _depth(r)))
    return records
