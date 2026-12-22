"""Tổng hợp token và chi phí LLM theo ngày, model, agent (chỉ admin xem qua API).

Nguồn chính: `traces/<yyyy-mm-dd>/llm_usage.ndjson`, mỗi dòng là một lần gọi model, ghi ngay trong
`BaseLLMClient.generate` nên mọi đường gọi (router, agent loop, RAG, soạn thảo...) đều được tính.
Ngày chưa có file này (dữ liệu cũ) thì dùng span `agent_loop.step` trong `traces/<yyyy-mm-dd>/*.jsonl`.
Span không có `tokens_in` được bỏ qua và đếm riêng trong `skipped_spans`.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections import defaultdict
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from opsagent.core.schemas import now_vn
from opsagent.core.trace import trace_day, trace_root

USAGE_SPAN = "agent_loop.step"
CALL_SPAN = "llm.call"
USAGE_FILE = "llm_usage.ndjson"  # không dùng đuôi .jsonl để danh sách run trong trace không nhận nhầm
MAX_RANGE_DAYS = 31

# Agent đang gọi model (AgentLoop đặt theo cấu hình); nơi khác để trống thì ghi "assistant".
CURRENT_AGENT: ContextVar[str | None] = ContextVar("llm_usage_agent", default=None)
_IN_CALL: ContextVar[bool] = ContextVar("llm_usage_in_call", default=False)
_WRITE_LOCK = threading.Lock()
_SKIP_PROVIDERS = {"fake", "demo", "mock"}
log = logging.getLogger("opsagent.usage")


def record_call(llm: Any, response: Any) -> None:
    """Ghi một dòng usage cho một lần gọi model. Lỗi ghi không được làm hỏng câu trả lời."""
    if os.getenv("OPSAGENT_USAGE_LOG", "1") == "0":
        return
    provider = str(getattr(response, "provider", "") or getattr(llm, "provider", "") or "")
    if provider in _SKIP_PROVIDERS:
        return
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    record = {
        "name": CALL_SPAN,
        "ts": now_vn().isoformat(),
        "agent": CURRENT_AGENT.get() or "assistant",
        "model": getattr(response, "model", "") or getattr(llm, "model", "") or "",
        "provider": provider,
        **usage.model_dump(),
    }
    try:
        folder = trace_root() / trace_day(record["ts"])
        folder.mkdir(parents=True, exist_ok=True)
        with _WRITE_LOCK, (folder / USAGE_FILE).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("Không ghi được usage LLM: %s", exc)


def wrap_generate(func: Any) -> Any:
    """Bọc `generate` của client: ghi usage một lần cho lời gọi ngoài cùng (client bọc client khác không đếm đôi)."""
    if getattr(func, "_usage_wrapped", False):
        return func

    def generate(self: Any, *args: Any, **kwargs: Any) -> Any:
        if _IN_CALL.get():
            return func(self, *args, **kwargs)
        token = _IN_CALL.set(True)
        try:
            response = func(self, *args, **kwargs)
        finally:
            _IN_CALL.reset(token)
        record_call(self, response)
        return response

    generate._usage_wrapped = True  # type: ignore[attr-defined]
    generate.__wrapped__ = func  # type: ignore[attr-defined]
    generate.__name__ = getattr(func, "__name__", "generate")
    generate.__doc__ = getattr(func, "__doc__", None)
    return generate


def _day_dirs(root: Path, start: date, end: date) -> list[Path]:
    out: list[Path] = []
    d = start
    while d <= end:
        p = root / d.isoformat()
        if p.is_dir():
            out.append(p)
        d += timedelta(days=1)
    return out


def aggregate(
    start: date,
    end: date,
    root: Path | str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Cộng usage theo (ngày, model, agent) trong khoảng [start, end]. Ném ValueError nếu khoảng sai."""
    if end < start:
        raise ValueError("Ngày kết thúc trước ngày bắt đầu.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ValueError(f"Khoảng tối đa {MAX_RANGE_DAYS} ngày.")

    base = Path(root) if root is not None else trace_root()
    rows: dict[tuple[str, str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "calls": 0,
            "tokens_in": 0,
            "cached_tokens": 0,
            "cache_write_tokens": 0,
            "tokens_out": 0,
            "cost_usd": 0.0,
        }
    )
    skipped = 0
    for day_dir in _day_dirs(base, start, end):
        calls_file = day_dir / USAGE_FILE
        # Ngày đã có nhật ký lời gọi thì chỉ đếm theo đó, tránh đếm đôi với span `agent_loop.step`.
        paths, wanted = (
            ([calls_file], CALL_SPAN) if calls_file.is_file() else (sorted(day_dir.glob("*.jsonl")), USAGE_SPAN)
        )
        for path in paths:
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        span = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if span.get("name") != wanted:
                        continue
                    if span.get("tokens_in") is None:
                        skipped += 1
                        continue
                    span_model = str(span.get("model") or "không rõ")
                    if model and span_model != model:
                        continue
                    key = (day_dir.name, span_model, str(span.get("agent") or "không rõ"))
                    row = rows[key]
                    row["calls"] += 1
                    row["tokens_in"] += int(span.get("tokens_in") or 0)
                    row["cached_tokens"] += int(span.get("cached_tokens") or 0)
                    row["cache_write_tokens"] += int(span.get("cache_write_tokens") or 0)
                    row["tokens_out"] += int(span.get("tokens_out") or 0)
                    row["cost_usd"] += float(span.get("cost_usd") or 0.0)

    items = [
        {"day": day, "model": m, "agent": a, **vals, "cost_usd": round(vals["cost_usd"], 8)}
        for (day, m, a), vals in sorted(rows.items())
    ]
    totals = {
        k: sum(i[k] for i in items) for k in ("calls", "tokens_in", "cached_tokens", "cache_write_tokens", "tokens_out")
    }
    totals["cost_usd"] = round(sum(i["cost_usd"] for i in items), 8)
    totals["cache_hit_ratio"] = round(totals["cached_tokens"] / totals["tokens_in"], 4) if totals["tokens_in"] else 0.0
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "items": items,
        "totals": totals,
        "skipped_spans": skipped,
    }
