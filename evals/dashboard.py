"""Đọc kết quả `python -m evals.run` cho dashboard eval (issue #73).

Chỉ đọc `evals/results/<run_id>/summary.json` do runner ghi, không tính lại và không chạy case. So sánh hai lần chạy
dùng lại `evals.run.compare`, nên hồi quy trên dashboard đúng định nghĩa của runner.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from evals.run import RESULTS_DIR, compare

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")  # tên thư mục lần chạy; chặn `..` và dấu phân cách đường dẫn


def _valid(data: Any) -> bool:
    """Đủ cấu trúc để list/load/compare không gặp KeyError (summary cũ thiếu `by_uc` thì bị bỏ qua)."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("cases"), list)
        and all(isinstance(c, dict) for c in data["cases"])
        and isinstance(data.get("totals"), dict)
        and isinstance(data.get("by_uc"), dict)
        and all(
            isinstance(v, dict) and {"pass_rate", "cost_usd", "latency_ms_avg"} <= v.keys()
            for v in data["by_uc"].values()
        )
    )


def _read(results_dir: Path, run_id: str) -> dict[str, Any] | None:
    if not RUN_ID_RE.match(run_id):
        return None
    path = Path(results_dir) / run_id / "summary.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if _valid(data) else None


def list_runs(results_dir: Path | str = RESULTS_DIR) -> list[dict[str, Any]]:
    """Mọi lần chạy đọc được, mới nhất trước. Không kèm danh sách case (nặng); xem `load_run`."""
    base = Path(results_dir)
    runs = []
    for path in sorted(base.glob("*/summary.json"), reverse=True):
        data = _read(base, path.parent.name)
        if data:
            runs.append({k: data.get(k) for k in ("run_id", "started_at", "args", "totals", "by_uc")})
    return runs


def load_run(run_id: str, results_dir: Path | str = RESULTS_DIR) -> dict[str, Any] | None:
    """Một lần chạy đầy đủ, mỗi case kèm danh sách metric không đạt (`failed_metrics`)."""
    data = _read(Path(results_dir), run_id)
    if data is None:
        return None
    cases = [
        # `*_strict` chỉ ghi để đối chiếu, không quyết định đạt hay trượt
        {
            **c,
            "failed_metrics": sorted(
                m for m, ok in (c.get("scores") or {}).items() if not ok and not m.endswith("_strict")
            ),
        }
        for c in data["cases"]
    ]
    return {**data, "cases": cases}


def compare_runs(base_id: str, current_id: str, results_dir: Path | str = RESULTS_DIR) -> dict[str, Any] | None:
    """So hai lần chạy: hồi quy, đã sửa, case mới/mất và chênh lệch theo UC (đạt, chi phí, độ trễ)."""
    base, current = _read(Path(results_dir), base_id), _read(Path(results_dir), current_id)
    if base is None or current is None:
        return None
    changes = compare(base, current)
    by_uc = {}
    for uc in sorted(set(base["by_uc"]) | set(current["by_uc"])):
        a, b = base["by_uc"].get(uc), current["by_uc"].get(uc)
        by_uc[uc] = {
            "base": a,
            "current": b,
            "pass_rate_delta": round(b["pass_rate"] - a["pass_rate"], 4) if a and b else None,
            "cost_usd_delta": round(b["cost_usd"] - a["cost_usd"], 6) if a and b else None,
            "latency_ms_avg_delta": b["latency_ms_avg"] - a["latency_ms_avg"] if a and b else None,
        }
    return {"base": base_id, "current": current_id, **changes, "by_uc": by_uc}
