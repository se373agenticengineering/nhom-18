"""API tổng hợp token LLM: chỉ người có quyền `llm.usage read` (admin) xem được."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request

from opsagent.api.audit_routes import _as_identity
from opsagent.core import usage
from opsagent.policy import hooks
from opsagent.policy.engine import IdentityLike
from opsagent.policy.messages import denial_message


def usage_router(identity_provider: Callable[[Request], IdentityLike | dict[str, Any]]) -> APIRouter:
    router = APIRouter()

    @router.get("/api/usage")
    def usage_report(
        request: Request,
        start: Annotated[date, Query(alias="from")],
        end: Annotated[date, Query(alias="to")],
        model: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dict[str, Any]:
        viewer = _as_identity(identity_provider(request))
        query_run = f"run_{uuid.uuid4().hex}"
        verdict = hooks.check_resource(viewer, "llm.usage", "read", run_id=query_run, tool="api:usage_report")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "llm.usage"))
        try:
            report = usage.aggregate(start, end, model=model)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return {"query_run_id": query_run, **report}

    return router
