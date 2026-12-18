"""Tổng hợp token và chi phí LLM theo ngày, model, agent từ trace (chỉ admin xem qua API).

Nguồn: span `agent_loop.step` trong `traces/<yyyy-mm-dd>/*.jsonl`, mỗi span có `tokens_in`,
`tokens_out`, `cached_tokens`, `cache_write_tokens` (nếu có), `cost_usd`, `model`, `provider`. Span không có `tokens_in`
(trace cũ trước khi ghi usage) được bỏ qua và đếm riêng trong `skipped_spans`.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from opsagent.core.trace import trace_root

USAGE_SPAN = "agent_loop.step"
MAX_RANGE_DAYS = 31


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
        for path in sorted(day_dir.glob("*.jsonl")):
            with path.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        span = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if span.get("name") != USAGE_SPAN:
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
