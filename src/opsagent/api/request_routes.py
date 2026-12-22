"""`GET /api/requests?status=open|done|all`: yêu cầu của chính người đăng nhập (và phiếu đang chờ họ duyệt)."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query

from opsagent.core.schemas import Identity
from opsagent.policy.engine import get_engine
from opsagent.work_requests import WorkRequests


def request_router(session: Callable[..., dict], db_dir: Path, *, hr_workflow: Any = None) -> APIRouter:
    router = APIRouter(prefix="/api/requests")

    @router.get("")
    def list_requests(
        current: Annotated[dict, Depends(session)],
        status: Annotated[Literal["open", "done", "all"], Query()] = "all",
    ):
        from opsagent.api.approvals import ApprovalService

        service = WorkRequests(
            db_dir, approvals=ApprovalService(approvals_db=Path(db_dir) / "approvals.db", hr_workflow=hr_workflow)
        )
        viewer = Identity(**current["identity"])
        items = service.list(viewer, status)
        for item in items:  # trang ngoài quyền thì không gửi link
            href = get_engine().visible_href(viewer, item["href"])
            item["href"] = None if href == "/requests" else href
        return {"items": items, "count": len(items)}

    return router
