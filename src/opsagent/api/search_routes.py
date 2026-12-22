"""`GET /api/search?q=` (bảng lệnh Ctrl+K) và `GET /api/history/{approval_id}` (lịch sử một phiếu)."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.core.schemas import Identity
from opsagent.policy.engine import get_engine
from opsagent.search import MIN_CHARS, Search
from opsagent.work_requests import History


def search_router(
    session: Callable[..., dict],
    db_dir: Path,
    *,
    hr_workflow: Any = None,
    employees: Callable[[dict], list[dict]] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api")

    def approvals() -> ApprovalService:
        return ApprovalService(approvals_db=Path(db_dir) / "approvals.db", hr_workflow=hr_workflow)

    @router.get("/search")
    def search(current: Annotated[dict, Depends(session)], q: Annotated[str, Query(max_length=100)] = ""):
        if len(q.strip()) < MIN_CHARS:
            raise HTTPException(422, f"Nhập ít nhất {MIN_CHARS} ký tự.")
        viewer = Identity(**current["identity"])
        groups = Search(db_dir, employees=employees, approvals=approvals()).search(viewer, current, q)
        shown = []
        for group in groups:  # kết quả dẫn tới trang ngoài quyền thì không hiện
            linked = [{**i, "href": get_engine().visible_href(viewer, i["href"])} for i in group["items"]]
            if items := [i for i in linked if i["href"]]:
                shown.append({**group, "items": items})
        return {"groups": shown}

    @router.get("/history/{approval_id}")
    def history(approval_id: str, current: Annotated[dict, Depends(session)]):
        try:
            events = History(db_dir, approvals=approvals()).get(Identity(**current["identity"]), approval_id)
        except ApprovalServiceError as exc:
            # Không phân biệt "không có" và "không được xem": không lộ phiếu của người khác có tồn tại hay không.
            status = 404 if exc.code in {"not_found", "policy_denied"} else exc.status_code
            raise HTTPException(status, "Không tìm thấy phiếu hoặc bạn không được xem.") from exc
        return {"events": events}

    return router
