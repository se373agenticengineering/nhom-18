"""API tra cứu trace cho màn hình audit và trace (#71): `GET /api/traces`, `GET /api/traces/{run_id}`.

Giám đốc và quản trị xem mọi run. Người khác chỉ thấy run của chính mình (mọi span có `user_id` là họ); run của
người khác trả 404 như không tồn tại để không lộ `run_id`. Trace đã được che khoá nhạy cảm (`redact`) lúc ghi.
"""

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from opsagent.core.trace import check_run_id, read_trace, redact, trace_root

TRACE_VIEWER_ROLES = frozenset({"director", "admin"})
MAX_RUNS = 200


def _can_view(viewer: dict[str, Any], spans: list[dict[str, Any]]) -> bool:
    if viewer.get("role") in TRACE_VIEWER_ROLES:
        return True
    # Span không ghi `user_id` (vd span hệ thống) không quyết định quyền; cần ít nhất một span có chủ,
    # và mọi span có chủ đều phải là người xem.
    owners = {s.get("user_id") for s in spans if s.get("user_id")}
    return owners == {viewer.get("user_id")}


def summarize_run(run_id: str, spans: list[dict[str, Any]]) -> dict[str, Any]:
    errors = [
        s for s in spans if s.get("kind") == "error" or (isinstance(s.get("output"), dict) and "error" in s["output"])
    ]
    return {
        "run_id": run_id,
        "started_at": spans[0]["ts"] if spans else None,
        "user_id": next((s.get("user_id") for s in spans if s.get("user_id")), None),
        "agents": sorted({s["agent"] for s in spans if s.get("agent")}),
        "spans": len(spans),
        "errors": len(errors),
        "duration_ms": sum(s.get("duration_ms") or 0 for s in spans if not s.get("parent_span_id")),
        "tokens_in": sum(s.get("tokens_in") or 0 for s in spans),
        "tokens_out": sum(s.get("tokens_out") or 0 for s in spans),
        "cost_usd": round(sum(s.get("cost_usd") or 0 for s in spans), 6),
    }


def trace_router(identity_of: Callable[[Request], dict[str, Any]], root: Path | str | None = None) -> APIRouter:
    router = APIRouter()

    def base() -> Path:
        return Path(root) if root is not None else trace_root()

    @router.get("/api/traces")
    def list_traces(
        request: Request,
        day: Annotated[date, Query(alias="date")],
        user_id: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dict[str, Any]:
        viewer = identity_of(request)
        folder = base() / day.isoformat()
        runs = []
        for path in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
            spans = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            spans.sort(key=lambda s: s["ts"])
            if not _can_view(viewer, spans):
                continue
            summary = summarize_run(path.stem, spans)
            if user_id and summary["user_id"] != user_id:
                continue
            runs.append(summary)
        runs.sort(key=lambda r: r["started_at"] or "", reverse=True)
        return {
            "date": day.isoformat(),
            "count": len(runs[:MAX_RUNS]),
            "truncated": len(runs) > MAX_RUNS,
            "runs": runs[:MAX_RUNS],
        }

    @router.get("/api/traces/{run_id}")
    def get_trace(run_id: str, request: Request) -> dict[str, Any]:
        viewer = identity_of(request)
        try:
            check_run_id(run_id)
        except ValueError:
            raise HTTPException(404, "Không có trace này.") from None
        spans = read_trace(run_id, base())
        if not spans or not _can_view(viewer, spans):
            raise HTTPException(404, "Không có trace này hoặc bạn không có quyền xem.")
        safe_spans = []
        for span in spans:
            item = dict(span)
            for key in ("input", "output"):
                if key in item:
                    item[key] = redact(item[key])
            safe_spans.append(item)
        return {
            "run_id": run_id,
            "count": len(safe_spans),
            "summary": summarize_run(run_id, safe_spans),
            "spans": safe_spans,
        }

    return router
