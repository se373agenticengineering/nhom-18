"""Backend FastAPI + SSE cho run của agent (`/runs`) và phê duyệt (`/approvals`).

API chỉ gọi `RunService` và `ApprovalService`; dùng chung cho cả web app và Telegram bot.

Chạy (dev): OPSAGENT_DEV=1 uvicorn opsagent.api.runs_app:app --reload --app-dir src

Chế độ dev (`dev=True`): danh tính lấy từ body, echo agent làm mặc định, chỉ nhận request từ máy local,
ai cũng xem được mọi run.
Ngoài dev phải truyền `service` (agent thật) và `identity_provider` (gateway/phiên đăng nhập tạo `Identity`);
chỉ chủ run và vai trò `RUN_VIEWER_ROLES` xem được run, người khác nhận 404 như run không tồn tại.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from opsagent.api.approvals import ApprovalDecisionBody, ApprovalError, ApprovalService
from opsagent.api.audit_routes import audit_router
from opsagent.core.schemas import Identity
from opsagent.finance.ocr import ALLOWED_EXTENSIONS, MAX_FILE_SIZE_BYTES
from opsagent.policy.engine import check
from opsagent.service import RunRecord, RunService, dev_identity

_INDEX = Path(__file__).with_name("static") / "index.html"
_MONITOR = Path(__file__).with_name("static") / "monitor.html"
# Địa chỉ máy gọi (socket), không phải header Host do client tự gửi. "testclient" là địa chỉ của TestClient.
_LOCAL_CLIENTS = {"127.0.0.1", "::1", "testclient"}
RUN_VIEWER_ROLES = frozenset({"admin", "director"})  # xem được run của người khác (màn hình quản trị)

IdentityProvider = Callable[[Request], Identity]


class RunCreate(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    identity: Identity | None = None  # chỉ nhận ở chế độ dev; ngoài dev danh tính do identity_provider gắn
    inputs: dict[str, Any] = Field(default_factory=dict)  # tham số phụ của kênh, vd submitted_at (UC-03)


class RunCreated(BaseModel):
    run_id: str
    events_url: str


class DraftCancelBody(BaseModel):
    draft_id: str = Field(min_length=1, max_length=80)
    revision: int = Field(ge=1)


def create_app(
    service: RunService | None = None,
    *,
    dev: bool = False,
    identity_provider: IdentityProvider | None = None,
    heartbeat_s: float = 15.0,
    approval_service: ApprovalService | None = None,
    upload_dir: Path | str | None = None,
    llm_startup: Any = None,
) -> FastAPI:
    """`llm_startup` (`LLMStartup`): kiểm tra LLM trong lifespan; hard error thì app không khởi động."""
    if not dev and (service is None or identity_provider is None):
        raise ValueError("Ngoài chế độ dev phải truyền `service` và `identity_provider`.")
    svc = service or RunService(allow_echo=True)
    apr_svc = approval_service or ApprovalService()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if llm_startup is not None:
            await asyncio.to_thread(llm_startup.start)  # probe chờ mạng, không chặn event loop
        try:
            yield
        finally:
            if llm_startup is not None:
                llm_startup.stop()
            svc.close()

    app = FastAPI(
        title="Gỗ Mộc Ops Agent",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if dev else None,  # T9: ngoài dev không công khai tài liệu API
        redoc_url="/redoc" if dev else None,
        openapi_url="/openapi.json" if dev else None,
    )
    app.state.service = svc
    app.state.approvals = apr_svc

    if dev:

        @app.middleware("http")
        async def local_only(request: Request, call_next: Callable) -> Any:
            if request.client is None or request.client.host not in _LOCAL_CLIENTS:
                return PlainTextResponse("Chế độ dev chỉ nhận request từ máy local.", status_code=403)
            return await call_next(request)

    def _viewer(request: Request) -> Identity:
        if identity_provider is not None:
            return identity_provider(request)
        base = dev_identity()
        dev_uid = request.headers.get("x-dev-user-id", "").strip()
        if dev_uid:
            return dev_identity(
                user_id=dev_uid,
                department=request.headers.get("x-dev-department", "").strip() or base.department,
                role=request.headers.get("x-dev-role", "").strip() or base.role,
                branch=request.headers.get("x-dev-branch", "").strip() or base.branch,
            )
        return base

    def _identity(body: RunCreate, request: Request) -> Identity:
        if identity_provider is not None:
            if body.identity is not None:
                raise HTTPException(status_code=400, detail="Không được tự khai identity; danh tính do gateway gắn.")
            return identity_provider(request)
        return body.identity or dev_identity()

    def _get(run_id: str, request: Request) -> RunRecord:
        record = svc.get_run(run_id)
        if record is not None and identity_provider is not None:
            viewer = identity_provider(request)
            if viewer.user_id != record.identity.user_id and viewer.role not in RUN_VIEWER_ROLES:
                record = None  # 404 thay vì 403 để không lộ run_id nào tồn tại
        if record is None:
            raise HTTPException(status_code=404, detail=f"Không có run {run_id}")
        return record

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _INDEX.read_text(encoding="utf-8")

    @app.get("/monitor", response_class=HTMLResponse)
    def monitor() -> str:
        return _MONITOR.read_text(encoding="utf-8")

    @app.post("/runs", status_code=202, response_model=RunCreated)
    def create_run(body: RunCreate, request: Request) -> RunCreated:
        run_id = svc.start_run(body.message, _identity(body, request), body.inputs)
        return RunCreated(run_id=run_id, events_url=f"/runs/{run_id}/events")

    @app.post("/uploads", status_code=201)
    async def upload_invoice(request: Request, ext: str = Query()) -> dict[str, str]:
        """Nhận tệp hoá đơn (body thô); tên tệp do server đặt để không ghi ra ngoài thư mục."""
        viewer = _viewer(request)
        if upload_dir is None:
            raise HTTPException(status_code=404, detail="Backend này không nhận tệp.")
        if not check(viewer, "finance.invoice", "read").allowed:
            raise HTTPException(status_code=403, detail="Bạn không có quyền gửi hoá đơn.")
        suffix = ext.lower()
        if suffix not in ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=422, detail="Chỉ nhận tệp PDF, PNG, JPG.")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_FILE_SIZE_BYTES:
                raise HTTPException(status_code=413, detail="Tệp vượt quá 10 MB.")
        if not data:
            raise HTTPException(status_code=422, detail="Tệp rỗng.")
        folder = Path(upload_dir)
        folder.mkdir(parents=True, exist_ok=True)
        name = f"upl_{uuid.uuid4().hex[:12]}{suffix}"
        (folder / name).write_bytes(data)
        return {"file": name}

    @app.get("/runs/{run_id}", response_model=RunRecord)
    def get_run(run_id: str, request: Request) -> RunRecord:
        return _get(run_id, request)

    @app.get("/threads")
    def list_threads(request: Request, limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
        viewer = _viewer(request)
        list_fn = getattr(svc.agent, "list_threads", None)
        return {"threads": list_fn(viewer, limit=limit) if callable(list_fn) else []}

    @app.get("/threads/{thread_id}")
    def get_thread(thread_id: str, request: Request) -> dict[str, Any]:
        viewer = _viewer(request)
        get_fn = getattr(svc.agent, "get_thread", None)
        thread = get_fn(viewer, thread_id) if callable(get_fn) else None
        if thread is None:
            raise HTTPException(status_code=404, detail=f"Không có phiên hội thoại {thread_id}")
        return thread

    @app.post("/threads/{thread_id}/draft/cancel")
    def cancel_draft(thread_id: str, body: DraftCancelBody, request: Request) -> dict[str, Any]:
        viewer = _viewer(request)
        cancel_fn = getattr(svc.agent, "cancel_draft", None)
        if not callable(cancel_fn):
            raise HTTPException(status_code=404, detail="Backend này không hỗ trợ bản nháp chat.")
        if not cancel_fn(viewer, thread_id, body.draft_id, body.revision):
            raise HTTPException(status_code=409, detail="Bản nháp đã thay đổi hoặc không còn hoạt động.")
        return {"cancelled": True, "thread_id": thread_id, "draft_id": body.draft_id}

    @app.delete("/threads/{thread_id}")
    def delete_thread(thread_id: str, request: Request) -> dict[str, Any]:
        viewer = _viewer(request)
        del_fn = getattr(svc.agent, "delete_thread", None)
        ok = bool(del_fn(viewer, thread_id)) if callable(del_fn) else False
        if not ok:
            raise HTTPException(status_code=404, detail=f"Không có phiên hội thoại {thread_id}")
        return {"deleted": True, "thread_id": thread_id}

    @app.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> StreamingResponse:
        _get(run_id, request)
        # EventSource tự gửi Last-Event-ID khi nối lại → chỉ phát các sự kiện sau id đó
        last_id = request.headers.get("last-event-id", "")
        after = int(last_id) + 1 if last_id.isdigit() else 0

        async def stream() -> AsyncIterator[str]:
            batches = svc.events(run_id, after=after, timeout=heartbeat_s)
            while True:
                # bus chờ bằng threading.Condition → chạy ở thread để không chặn event loop
                batch = await asyncio.to_thread(next, batches, None)
                if batch is None:
                    return
                if not batch:
                    yield ": heartbeat\n\n"
                for ev in batch:
                    yield f"id: {ev.seq}\nevent: {ev.type}\ndata: {ev.model_dump_json()}\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/approvals")
    def list_approvals(
        request: Request,
        status: str | None = Query(default=None),
        kind: str | None = Query(default=None),
    ) -> dict[str, Any]:
        viewer = _viewer(request)
        try:
            return {"approvals": apr_svc.list_approvals(viewer, status=status, kind=kind)}
        except ApprovalError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    @app.get("/approvals/{approval_id}")
    def get_approval(approval_id: str, request: Request) -> dict[str, Any]:
        viewer = _viewer(request)
        try:
            return apr_svc.get_approval(viewer, approval_id)
        except ApprovalError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    @app.post("/approvals/{approval_id}/decision")
    def decide_approval(approval_id: str, body: ApprovalDecisionBody, request: Request) -> dict[str, Any]:
        viewer = _viewer(request)
        try:
            return apr_svc.decide(viewer, approval_id, body.decision, body.note)
        except ApprovalError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message},
            ) from exc

    # Tra cứu audit (UC-09) chỉ có khi danh tính do gateway gắn; chế độ dev tự khai danh tính nên không mở.
    if identity_provider is not None:
        app.include_router(audit_router(identity_provider))

    return app


def create_dev_demo_app() -> FastAPI:
    """Dựng app dev cục bộ nối `DemoOpsAgent` + LLM thật + `HRWorkflow` + `ApprovalService`.

    LLM dựng từ môi trường qua `LLMStartup`; thiếu cấu hình hoặc key sai thì lifespan từ chối khởi động.
    """
    from dotenv import load_dotenv

    from opsagent.api.demo_agent import DemoOpsAgent, finance_resume
    from opsagent.assistant.llm_startup import LLMStartup
    from opsagent.hr.workflow import HRWorkflow

    root = Path(__file__).resolve().parents[3]
    load_dotenv(root / ".env")
    startup = LLMStartup.resolve()
    llm = startup.llm
    db_dir = Path(os.getenv("DB_DIR", root / "var"))
    offline = getattr(llm, "provider", "") in {"fake", "demo", "mock"}
    hr_workflow = HRWorkflow(
        data_dir=db_dir / "uc03",
        fixture_dir=root / "data" / "hr",
        llm=None if offline else llm,
        company_db=db_dir / "hr.db",
    )
    upload_dir = db_dir / "uploads"
    agent = (
        DemoOpsAgent(
            llm=llm,
            hr_workflow=hr_workflow,
            db_dir=db_dir,
            kb_dir=root / "data" / "kb",
            upload_dir=upload_dir,
            llm_ready=lambda: startup.ready,
        )
        if llm is not None
        else None
    )
    service = RunService(agent=agent) if agent is not None else RunService(allow_echo=True)
    approvals = ApprovalService(
        approvals_db=db_dir / "approvals.db",
        hr_workflow=hr_workflow,
        schedule_service=agent.schedule_service if agent is not None else None,
        on_resume=finance_resume(db_dir),
    )
    return create_app(service, dev=True, approval_service=approvals, upload_dir=upload_dir, llm_startup=startup)


def _module_app() -> FastAPI | None:
    """App cho `uvicorn opsagent.api.runs_app:app`; chưa có gateway thật nên chỉ dựng ở chế độ dev."""
    if os.environ.get("OPSAGENT_DEV") != "1":
        return None
    return create_dev_demo_app()


app = _module_app()
