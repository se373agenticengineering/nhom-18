"""Route của Gỗ Mộc Workspace trên cổng 8000.

- `GET /api/actions`, `POST /api/actions/{name}`: người dùng tự thao tác qua lớp action dùng chung
  (`opsagent.actions`), cùng đường kiểm quyền 2 tầng và audit với trợ lý.
- `/api/assistant/*`: API run của trợ lý (cùng mã với cổng 8001) gắn vào phiên đăng nhập web,
  danh tính lấy từ phiên phía server; trình duyệt không tự khai danh tính.
- Các trang tĩnh mới của workspace (`web/*.html`).
"""

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from opsagent.actions import ActionExecutor
from opsagent.core.schemas import Identity
from opsagent.policy.engine import get_engine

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
    "crm.js": "text/javascript",
    "app.js": "application/javascript",
}


class ActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: dict[str, Any] = Field(default_factory=dict)
    draft_id: str | None = Field(default=None, max_length=80)
    thread_id: str | None = Field(default=None, max_length=120)
    revision: int | None = Field(default=None, ge=1)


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
    draft_store_provider: Callable[[], Any] | None = None,
) -> APIRouter:
    router = APIRouter()
    web = root / "web"
    state: dict[str, ActionExecutor] = {}
    draft_submit_lock = threading.RLock()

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
        viewer = identity(current)
        engine = get_engine()
        # `askable`: việc trợ lý được giao cho vai trò này (tầng 1), gồm cả việc không có nút thao tác tay
        askable = [n for n, rule in engine.actions.items() if engine.check(viewer, rule.resource, rule.action).allowed]
        if engine.check(viewer, "scheduler.job", "create").allowed:
            askable.append("scheduler.job.create")
        return {
            "actions": executor().allowed_actions(viewer),
            "askable": sorted(askable),
            "pages": engine.allowed_pages(viewer),
        }

    @router.post("/api/actions/{name}")
    def run_action(name: str, body: ActionBody, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        viewer = identity(current)
        if body.draft_id is None and body.thread_id is None and body.revision is None:
            result = executor().run(viewer, name, body.inputs, via="manual")
            return result.model_dump(mode="json")
        if not body.draft_id or not body.thread_id or body.revision is None or draft_store_provider is None:
            raise HTTPException(422, "Thiếu thông tin bản nháp để gửi.")
        store = draft_store_provider()
        if store is None:
            raise HTTPException(409, "Không thể kiểm tra trạng thái bản nháp.")
        with draft_submit_lock:
            state_before = store.get_draft_state(viewer.user_id, body.thread_id)
            draft_before = (state_before or {}).get("draft")
            if (
                not draft_before
                or draft_before.get("draft_id") != body.draft_id
                or state_before.get("revision") != body.revision
                or draft_before.get("action") != name
            ):
                raise HTTPException(409, "Bản nháp đã thay đổi hoặc không còn hoạt động. Hãy tải bản mới nhất.")
            closed_revision = store.close_active_draft(
                viewer.user_id,
                body.thread_id,
                body.draft_id,
                expected_revision=body.revision,
                status="submitting",
            )
            if closed_revision is None:
                raise HTTPException(409, "Bản nháp đã được gửi, hủy hoặc cập nhật ở nơi khác.")
            result = executor().run(viewer, name, body.inputs, via="manual")
            unknown_outcome = result.error is not None and (
                result.outcome == "unknown"
                or (result.outcome is None and result.error.code in {"tool_error", "tool_timeout", "internal"})
            )
            if unknown_outcome:
                # Chưa rõ tool đã ghi hay chưa (timeout, ngoại lệ giữa chừng): giữ draft đã đóng, đánh dấu
                # `outcome_unknown` để đối soát; không mở lại vì gửi lại có thể tạo phiếu trùng.
                store.mark_draft_outcome_unknown(
                    viewer.user_id,
                    body.thread_id,
                    body.draft_id,
                    expected_revision=closed_revision,
                    run_id=result.run_id,
                )
                store.record_turn(
                    thread_id=body.thread_id,
                    user_id=viewer.user_id,
                    run_id=result.run_id,
                    user_message="",
                    assistant_answer=(
                        "Chưa xác định được yêu cầu đã được ghi hay chưa. Hãy kiểm tra mục Phê duyệt "
                        f"trước khi gửi lại (mã chạy {result.run_id})."
                    ),
                    route="action",
                    intent="draft_submit_unknown",
                    meta={"action": name, "unknown_run_id": result.run_id},
                )
            elif result.error is not None:
                # Chắc chắn chưa ghi gì (thiếu dữ liệu, bị từ chối quyền, dịch vụ chưa sẵn sàng): mở lại draft.
                reopened_revision = store.reopen_active_draft(
                    viewer.user_id,
                    body.thread_id,
                    body.draft_id,
                    expected_revision=closed_revision,
                )
                restored_draft = None
                restored_revision = reopened_revision
                if reopened_revision is not None and result.error.code == "validation_failed":
                    current_state = store.get_draft_state(viewer.user_id, body.thread_id)
                    current_draft = (current_state or {}).get("draft") or draft_before
                    current_inputs = dict(current_draft.get("inputs") or {})
                    allowed_fields = set(current_inputs) | set(current_draft.get("missing", []))
                    submitted = {key: value for key, value in body.inputs.items() if key in allowed_fields}
                    current_inputs.update(submitted)
                    missing = [
                        key
                        for key in current_draft.get("missing", [])
                        if submitted.get(key) in (None, "") and current_inputs.get(key) in (None, "")
                    ]
                    if result.field in allowed_fields and current_inputs.get(result.field) in (None, ""):
                        missing = sorted(set(missing) | {result.field})
                    restored_draft = {
                        **current_draft,
                        "inputs": current_inputs,
                        "missing": missing,
                        "status": "active",
                    }
                    restored_revision = store.save_active_draft(
                        viewer.user_id,
                        body.thread_id,
                        restored_draft,
                        expected_revision=reopened_revision,
                    )
                elif reopened_revision is not None:
                    current_state = store.get_draft_state(viewer.user_id, body.thread_id)
                    restored_draft = (current_state or {}).get("draft")
                if restored_draft is not None and restored_revision is not None:
                    store.record_turn(
                        thread_id=body.thread_id,
                        user_id=viewer.user_id,
                        run_id=result.run_id,
                        user_message="",
                        assistant_answer=result.summary,
                        route="action",
                        intent="draft_submit_needs_info",
                        meta={"active_draft": {**restored_draft, "revision": restored_revision}},
                    )
            else:
                store.finish_active_draft(
                    viewer.user_id, body.thread_id, body.draft_id, expected_revision=closed_revision
                )
            if result.error is None and result.approval_id:
                store.record_turn(
                    thread_id=body.thread_id,
                    user_id=viewer.user_id,
                    run_id=result.run_id,
                    user_message="",
                    assistant_answer=result.summary,
                    route="action",
                    intent="draft_submit",
                    meta={"approval_id": result.approval_id, "action": name},
                )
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
    llm_ready: Callable[[], bool] | None = None,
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
    if llm is None:
        # Thiếu cấu hình LLM: lifespan sẽ từ chối khởi động, không gắn trợ lý.
        application.state.assistant_enabled = False
        return
    from opsagent.api.demo_agent import DemoOpsAgent, finance_resume

    agent = DemoOpsAgent(
        llm=llm,
        hr_workflow=hr_workflow,
        schedule_service=schedule_service,
        db_dir=db_dir,
        kb_dir=kb_dir,
        upload_dir=upload_dir,
        confirm_writes=True,
        llm_ready=llm_ready,
        trace_root=trace_dir,
    )
    application.state.chat_threads = agent.threads
    service = RunService(agent=agent, trace_dir=trace_dir)
    schedule = agent.schedule_service
    on_resume = finance_resume(db_dir)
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
    application.state.assistant_enabled = True
    application.mount("/api/assistant", sub)
