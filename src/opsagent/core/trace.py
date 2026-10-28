"""Trace JSONL theo run_id (contracts §7).

Mỗi span ghi 1 dòng vào `traces/<yyyy-mm-dd>/<run_id>.jsonl` khi span kết thúc.
Thư mục gốc đổi được qua biến môi trường `OPSAGENT_TRACE_DIR`.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

KINDS = ("node", "llm", "tool", "mcp", "skill", "policy", "approval", "error")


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
        self.run_id = run_id or new_id()
        self.root = Path(root) if root is not None else trace_root()
        self._ctx = {
            "user_id": user_id,
            "role": role,
            "department": department,
            "job_id": job_id,
            "period": period,
        }
        self._stack: list[str] = []
        self._path: Path | None = None

    @property
    def user_id(self) -> str | None:
        return self._ctx["user_id"]

    @property
    def path(self) -> Path:
        if self._path is None:
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            self._path = self.root / day / f"{self.run_id}.jsonl"
        return self._path

    @contextmanager
    def span(
        self,
        kind: str,
        name: str,
        *,
        agent: str | None = None,
        input: Any = None,
        skill: dict[str, str] | None = None,
    ) -> Iterator[Span]:
        if kind not in KINDS:
            raise ValueError(f"kind không hợp lệ: {kind!r}, chọn một trong {KINDS}")
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": self.run_id,
            "span_id": new_id(),
            "parent_span_id": self._stack[-1] if self._stack else None,
            "kind": kind,
            "name": name,
            "agent": agent,
            **self._ctx,
            "input": input,
            "output": None,
            "duration_ms": 0,
            "tokens_in": None,
            "tokens_out": None,
            "cost_usd": None,
            "skill": skill,
        }
        span = Span(record)
        self._stack.append(record["span_id"])
        start = time.perf_counter()
        try:
            yield span
        except Exception as exc:
            record["output"] = {"error": f"{type(exc).__name__}: {exc}"}
            raise
        finally:
            self._stack.pop()
            record["duration_ms"] = round((time.perf_counter() - start) * 1000)
            self._write(record)

    def _write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line)


def read_trace(run_id: str, root: Path | str | None = None) -> list[dict[str, Any]]:
    """Toàn bộ span của một run_id, theo thứ tự thời gian bắt đầu."""
    base = Path(root) if root is not None else trace_root()
    records: list[dict[str, Any]] = []
    for path in sorted(base.glob(f"*/{run_id}.jsonl")):
        with path.open(encoding="utf-8") as f:
            records.extend(json.loads(line) for line in f if line.strip())
    # span cha ghi sau con (ghi khi kết thúc), nên sắp lại theo ts bắt đầu
    records.sort(key=lambda r: r["ts"])
    return records
