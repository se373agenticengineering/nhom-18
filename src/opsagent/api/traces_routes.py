"""API xem màn hình Audit `/audit` và chi tiết Trace theo `run_id` (UC-09, fix_be.md §2.1)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from opsagent.core.schemas import Identity
from opsagent.core.trace import check_run_id, read_trace, redact
from opsagent.policy import hooks
from opsagent.policy.messages import denial_message

ROOT = Path(__file__).resolve().parents[3]

_FALLBACK_HTML = (
    "<!doctype html><html lang='vi'><head><meta charset='utf-8'><title>Audit Log &amp; Trace</title></head>"
    "<body><h1>Tra cứu Audit Log &amp; Chi tiết Trace (UC-09)</h1>"
    "<p>Giao diện tĩnh đang chờ bổ sung tại web/audit.html; "
    "API GET /api/audit và GET /api/traces/{run_id} đã sẵn sàng.</p>"
    "</body></html>"
)


def traces_router(
    session_dep: Callable[..., dict[str, Any]],
    *,
    trace_root: Path | str | None = None,
    web_dir: Path | str | None = None,
) -> APIRouter:
    router = APIRouter()
    resolved_web = Path(web_dir or ROOT / "web")

    @router.get("/audit", response_class=HTMLResponse)
    def audit_page() -> str:
        page = resolved_web / "audit.html"
        return page.read_text(encoding="utf-8") if page.is_file() else _FALLBACK_HTML

    @router.get("/api/traces/{run_id}")
    def get_trace(
        run_id: str,
        request: Request,
    ) -> dict[str, Any]:
        current = session_dep(request)
        viewer = Identity(**current["identity"])
        query_run = f"run_trace_{uuid.uuid4().hex[:10]}"
        verdict = hooks.check_resource(viewer, "audit.log", "read", run_id=query_run, tool="api:trace_read")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "audit.log"))
        try:
            clean_id = check_run_id(run_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        raw_spans = read_trace(clean_id, root=trace_root)
        if not raw_spans:
            raise HTTPException(404, f"Không tìm thấy trace cho run_id {clean_id}.")
        spans = []
        for span in raw_spans:
            item = dict(span)
            for key in ("input", "output"):
                if key in item:
                    item[key] = redact(item[key])
            spans.append(item)
        return {"run_id": clean_id, "count": len(spans), "spans": spans}

    return router
