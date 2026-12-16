"""Route của Gỗ Mộc Workspace trên cổng 8000.

- `GET /api/actions`, `POST /api/actions/{name}`: người dùng tự thao tác qua lớp action dùng chung
  (`opsagent.actions`), cùng đường kiểm quyền 2 tầng và audit với trợ lý.
- `/api/assistant/*`: API run của trợ lý (cùng mã với cổng 8001) gắn vào phiên đăng nhập web,
  danh tính lấy từ phiên phía server; trình duyệt không tự khai danh tính.
- Các trang tĩnh mới của workspace (`web/*.html`).
"""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from opsagent.actions import ActionExecutor
from opsagent.core.schemas import Identity

log = logging.getLogger(__name__)

PAGES = {
    "/login": "login.html",
    "/home": "home.html",
    "/inventory": "inventory.html",
    "/transfers": "transfers.html",
    "/sales": "sales.html",
    "/cs": "cs.html",
    "/approvals": "approvals.html",
    "/marketing": "marketing.html",
    "/assistant": "assistant.html",
}
ASSETS = {
    "app.css": "text/css",
    "app.js": "application/javascript",
}


class ActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: dict[str, Any] = Field(default_factory=dict)


def build_executor(
    db_dir: Path,
    hr_workflow: Any = None,
    approvals: Any = None,
    cs: Any = None,
    trace_root: Path | str | None = None,
    audit_path: Path | str | None = None,
) -> ActionExecutor:
    """Executor nối các tool nghiệp vụ đọc cùng CSDL demo với phần còn lại của app."""
    from opsagent.api.approvals import ApprovalService
    from opsagent.cs.workflow import CSWorkflow
    from opsagent.mcp.crm_mcp import CrmTools
    from opsagent.mcp.inventory_mcp import InventoryTools
    from opsagent.mcp.ledger_mcp import LedgerTools
    from opsagent.sales.service import SalesService

    approval_svc = approvals or ApprovalService(
        approvals_db=db_dir / "approvals.db",
        hr_workflow=hr_workflow,
    )
    cs_wf = cs or CSWorkflow(data_dir=db_dir / "uc11", db_dir=db_dir)
    return ActionExecutor(
        inventory=InventoryTools(db_dir, audit_path=audit_path),
        ledger=LedgerTools(db_dir, audit_path=audit_path),
        crm=CrmTools(db_dir, audit_path=audit_path),
        sales=SalesService(db_dir, trace_root, audit_path=audit_path),
        hr=hr_workflow,
        approvals=approval_svc,
        cs=cs_wf,
        audit_path=audit_path,
    )


def workspace_router(
    session: Callable[[Request], dict],
    *,
    root: Path,
    executor_factory: Callable[[], ActionExecutor],
) -> APIRouter:
    router = APIRouter()
    web = root / "web"
    state: dict[str, ActionExecutor] = {}

    def executor() -> ActionExecutor:
        if "ex" not in state:
            state["ex"] = executor_factory()
        return state["ex"]

    def identity(current: dict) -> Identity:
        return Identity(**current["identity"])

    # Mỗi route đóng tên tệp và MIME bằng closure, không nhận tham số từ query (tránh đọc tệp tuỳ ý).
    def make_page(name: str):
        def page() -> str:
            return (web / name).read_text(encoding="utf-8")

        return page

    def make_asset(name: str, media: str):
        def asset() -> PlainTextResponse:
            return PlainTextResponse((web / name).read_text(encoding="utf-8"), media_type=media)

        return asset

    for path, name in PAGES.items():
        router.add_api_route(path, make_page(name), methods=["GET"], response_class=HTMLResponse)

    for name, media in ASSETS.items():
        router.add_api_route(f"/web/{name}", make_asset(name, media), methods=["GET"])

    @router.get("/approvals-inbox")
    def approvals_inbox() -> RedirectResponse:
        return RedirectResponse("/approvals", status_code=302)

    @router.get("/api/actions")
    def list_actions(current: Annotated[dict, Depends(session)]) -> dict[str, list[str]]:
        return {"actions": executor().allowed_actions(identity(current))}

    @router.post("/api/actions/{name}")
    def run_action(name: str, body: ActionBody, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        result = executor().run(identity(current), name, body.inputs, via="manual")
        return result.model_dump(mode="json")

    return router


def mount_assistant(
    application: FastAPI,
    session: Callable[[Request], dict],
    *,
    llm: Any,
    db_dir: Path,
    kb_dir: Path,
    hr_workflow: Any,
    schedule_service: Any = None,
    trace_dir: Path | str | None = None,
    marketing_calendar: Any = None,
) -> None:
    """Gắn API run của trợ lý vào `/api/assistant`, danh tính lấy từ phiên web (kèm kiểm CSRF)."""
    from opsagent.api.approvals import ApprovalService
    from opsagent.api.runs_app import create_app as create_runs_app
    from opsagent.service import RunService

    def provider(request: Request) -> Identity:
        try:
            return Identity(**session(request)["identity"])
        except HTTPException:
            raise
        except Exception as exc:  # pragma: no cover - phòng thủ
            raise HTTPException(401, "Hãy đăng nhập bằng mã demo.") from exc

    upload_dir = db_dir / "uploads"
    schedule = schedule_service
    if llm is not None:
        from opsagent.api.demo_agent import DemoOpsAgent, finance_resume

        agent = DemoOpsAgent(
            llm=llm,
            hr_workflow=hr_workflow,
            schedule_service=schedule_service,
            db_dir=db_dir,
            kb_dir=kb_dir,
            upload_dir=upload_dir,
            confirm_writes=True,
            trace_root=trace_dir,
        )
        service = RunService(agent=agent, trace_dir=trace_dir)
        schedule = agent.schedule_service
        on_resume = finance_resume(db_dir)
    else:
        # Không có LLM: trợ lý chỉ phản hồi lại, giao diện báo rõ chế độ này.
        service = RunService(allow_echo=True, trace_dir=trace_dir)
        on_resume = None
    approvals = ApprovalService(
        approvals_db=db_dir / "approvals.db",
        hr_workflow=hr_workflow,
        schedule_service=schedule,
        on_resume=on_resume,
        marketing_calendar=marketing_calendar,
    )
    sub = create_runs_app(
        service,
        identity_provider=provider,
        approval_service=approvals,
        upload_dir=upload_dir,
    )
    application.state.assistant_enabled = llm is not None
    application.mount("/api/assistant", sub)
