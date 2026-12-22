"""API thông báo: `GET /api/notifications`, `POST /api/notifications/read` (CSRF do `session` kiểm)."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from opsagent.core.schemas import Identity
from opsagent.notifications import NotificationFeed
from opsagent.policy.engine import get_engine


class ReadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=100)
    all: bool = False


def notification_router(
    session: Callable[..., dict],
    db_dir: Path,
    *,
    hr_workflow: Any = None,
    reports: Callable[[str], list[dict]] | None = None,
    feed: NotificationFeed | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/notifications")

    def service() -> NotificationFeed:
        if feed is not None:
            return feed
        from opsagent.api.approvals import ApprovalService

        return NotificationFeed(
            db_dir,
            approvals=ApprovalService(approvals_db=Path(db_dir) / "approvals.db", hr_workflow=hr_workflow),
            reports=reports,
        )

    @router.get("")
    def list_notifications(current: Annotated[dict, Depends(session)]):
        viewer = Identity(**current["identity"])
        items = [{**i, "href": get_engine().visible_href(viewer, i["href"])} for i in service().list(viewer)]
        return {"items": items, "unread": sum(1 for i in items if not i["read"])}

    @router.post("/read")
    def mark_read(body: ReadBody, current: Annotated[dict, Depends(session)]):
        if body.all == (body.ids is not None):
            raise HTTPException(422, "Gửi đúng một trong hai: ids hoặc all=true.")
        ident = Identity(**current["identity"])
        marked = service().mark_read(ident, body.ids, all_=body.all)
        return {"marked": marked}

    return router
