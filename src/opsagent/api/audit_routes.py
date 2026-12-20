"""API tra cứu audit log (UC-09, #61): `GET /api/audit`.

Router dùng chung cho mọi app: app truyền `identity_provider` (phiên đăng nhập / gateway) để lấy
`Identity`; người xem phải có quyền `audit.log read` (`admin`, `director`). Mỗi lần tra cứu, kể cả
bị từ chối, ghi 1 dòng audit `api:audit_query`. Chỉ đọc: không có route xoá hay sửa.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from opsagent.core.trace import local_trace_ids
from opsagent.policy import audit, hooks
from opsagent.policy.engine import IdentityLike
from opsagent.policy.messages import denial_message

MAX_LIMIT = 1000
MAX_RANGE_DAYS = 31


def audit_router(
    identity_provider: Callable[[Request], IdentityLike | dict[str, Any]], trace_dir: Path | str | None = None
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/audit")
    def audit_query(
        request: Request,
        user_id: Annotated[str | None, Query(max_length=64)] = None,
        run_id: Annotated[str | None, Query(max_length=128)] = None,
        day: Annotated[date | None, Query(alias="date")] = None,
        start: Annotated[datetime | None, Query(alias="from")] = None,
        end: Annotated[datetime | None, Query(alias="to")] = None,
        decision: Annotated[str | None, Query(pattern="^(allow|deny)$")] = None,
        via: Annotated[str | None, Query(pattern="^(manual|assistant|schedule|unknown)$")] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 200,
    ) -> dict[str, Any]:
        viewer = _as_identity(identity_provider(request))
        if day is not None and (start is not None or end is not None):
            raise HTTPException(422, "Chỉ dùng `date` hoặc cặp `from`/`to`, không dùng cả hai.")
        if day is not None:
            start, end = audit.day_range(day)
        if start is not None and end is not None:
            lo, hi = audit.as_utc(start), audit.as_utc(end)
            if lo >= hi or hi - lo > timedelta(days=MAX_RANGE_DAYS):
                raise HTTPException(422, f"Khoảng thời gian không hợp lệ hoặc quá {MAX_RANGE_DAYS} ngày.")
        if user_id is None and run_id is None and start is None:
            raise HTTPException(422, "Cần ít nhất một bộ lọc: `user_id`, `run_id` hoặc khoảng thời gian.")

        query_run = f"run_{uuid.uuid4().hex}"
        verdict = hooks.check_resource(viewer, "audit.log", "read", run_id=query_run, tool="api:audit_query")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "audit.log"))
        records = audit.query(
            user_id=user_id,
            run_id=run_id,
            start=start,
            end=end,
            decision=decision,
            via=via,
            limit=limit + 1,
            newest_first=True,
        )
        truncated = len(records) > limit
        traced = local_trace_ids(trace_dir)
        records = [
            {**r, "via": audit.record_via(r), "has_trace": None if traced is None else r.get("run_id") in traced}
            for r in records[:limit]
        ]
        check = audit.verify()
        return {
            "query_run_id": query_run,
            "filters": {
                "user_id": user_id,
                "run_id": run_id,
                "from": start.isoformat() if start else None,
                "to": end.isoformat() if end else None,
                "decision": decision,
                "via": via,
            },
            "count": len(records),
            "truncated": truncated,
            "records": records,
            "chain": {"ok": check.ok, "lines": check.lines, "bad_line": check.bad_line, "error": check.error},
        }

    return router


class _Identity:
    def __init__(self, raw: dict[str, Any]):
        self.user_id = raw.get("user_id")
        self.department = raw.get("department")
        self.role = raw.get("role")


def _as_identity(value: IdentityLike | dict[str, Any]) -> IdentityLike:
    return _Identity(value) if isinstance(value, dict) else value
