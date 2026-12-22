"""Local, fictional UC-03 demo. Run with uvicorn on 127.0.0.1 only.

The demo codes are public test identities, not production authentication.
Business requests cannot supply an Identity; it comes from a server session.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from opsagent.api.audit_routes import audit_router
from opsagent.api.cs_routes import cs_router
from opsagent.api.employee_directory import EmployeeDirectory, EmployeeForm, matches_password
from opsagent.api.invoices_routes import invoices_router
from opsagent.api.sales_routes import sales_router
from opsagent.api.sop_routes import _UNSET as _SOP_UNSET
from opsagent.api.sop_routes import sop_router
from opsagent.api.trace_routes import trace_router
from opsagent.api.usage_routes import usage_router
from opsagent.api.workspace_routes import build_executor, mount_assistant, workspace_router
from opsagent.assistant.llm_startup import LLMStartup
from opsagent.core.schemas import Identity
from opsagent.gateway.telegram import TelegramGateway
from opsagent.gateway.telegram_links import LINK_TTL, LinkError, TelegramLinks
from opsagent.graph.classify import current_date
from opsagent.hr.schemas import HRFailure
from opsagent.policy import audit, hooks
from opsagent.policy.messages import denial_message

log = logging.getLogger(__name__)

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "testserver"})


def _allowed_hosts() -> frozenset[str]:
    """Host được phục vụ: mặc định chỉ localhost; OPSAGENT_PUBLIC_HOSTS (cách nhau bằng dấu phẩy) thêm host khác."""
    extra = {h.strip().lower() for h in os.environ.get("OPSAGENT_PUBLIC_HOSTS", "").split(",") if h.strip()}
    return LOCAL_HOSTS | extra


_LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1", "testclient"})


def _is_direct_local_request(request: Request) -> bool:
    """Request gửi thẳng từ chính máy chạy app, không qua proxy.

    Không tin riêng header `Host` vì người gửi tự đặt được: sau Caddy ở chế độ `:80`, `Host: localhost`
    vẫn tới app. Cần đồng thời Host là localhost, địa chỉ socket là loopback và không có `X-Forwarded-For`
    (request qua Caddy luôn có header này).
    """
    client = request.client.host if request.client else ""
    return (
        request.url.hostname in LOCAL_HOSTS and client in _LOOPBACK_CLIENTS and "x-forwarded-for" not in request.headers
    )


ROOT = Path(__file__).resolve().parents[3]
COOKIE = "gomoc_demo_session"
DEMO_CODES = {
    "taixe": "emp_driver_001",
    "nhanvien-kho": "emp_010",
    "nhanvien-012": "emp_012",
    "nhanvien-014": "emp_014",
    "nhanvien-015": "emp_015",
    "quanly-q1": "emp_011",
    "quanly-q3": "emp_016",
    "nhanvien-q3": "emp_017",
    "quanly-binhthanh": "emp_021",
    "nhanvien-binhthanh": "emp_022",
    "quanly-phunhuan": "emp_026",
    "nhanvien-phunhuan": "emp_027",
    "quanly-thuduc": "emp_031",
    "nhanvien-thuduc": "emp_032",
    "quanly-kho": "emp_009",
    "nhansu": "emp_002",
    "banhang": "emp_018",
    "truongbanhang": "emp_006",
    "ketoan": "emp_005",
    "ketoantruong": "emp_004",
    "marketing": "emp_036",
    "marketingtruong": "emp_007",
    "cskh": "emp_008",
    "giamdoc": "emp_001",
    "quantri": "admin",
}

_FICTIONAL_ADMIN = {
    "employee_id": "admin",
    "name": "Quản trị hệ thống (hư cấu)",
    "department": "ops",
    "role": "admin",
    "branch": "hq",
    "status": "active",
}


def _load_demo_employees(fixture_dir: Path) -> dict[str, dict]:
    """Nạp danh bạ demo từ `fixture_dir/employees.json`, bổ sung nhân viên công ty và tài khoản admin hư cấu."""
    employees: dict[str, dict] = {}
    company_emp = ROOT / "data" / "company" / "employees.json"
    if company_emp.is_file():
        for e in json.loads(company_emp.read_text(encoding="utf-8-sig")):
            employees[e["employee_id"]] = e
    hr_emp = fixture_dir / "employees.json"
    if hr_emp.is_file():
        for e in json.loads(hr_emp.read_text(encoding="utf-8-sig")):
            employees[e["employee_id"]] = e
    employees.setdefault("admin", dict(_FICTIONAL_ADMIN))
    return employees


def _default_schedule(data_dir, llm=None):
    try:
        from opsagent.scheduler.service import ScheduleService

        return ScheduleService(data_dir, llm=llm)
    except ImportError:

        class _FallbackSchedule:
            def list_jobs(self, _ident):
                return []

            def list_runs(self, _ident, _job_id):
                return []

            def propose(self, _ident, _msg):
                raise HTTPException(503, "Scheduler chưa sẵn sàng (thiếu sqlalchemy).")

            def confirm(self, _ident, _cid):
                raise HTTPException(503, "Scheduler chưa sẵn sàng (thiếu sqlalchemy).")

        return _FallbackSchedule()


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    code: str = Field(min_length=1, max_length=64)
    # Khung đăng nhập thường gửi kèm mật khẩu; thẻ chọn nhanh tài khoản demo thì không.
    password: str | None = Field(default=None, max_length=128)


# Mật khẩu chung của bản demo (dữ liệu hư cấu); đặt OPSAGENT_DEMO_PASSWORD để đổi.
DEMO_PASSWORD_DEFAULT = "gomoc"

# Giới hạn đăng nhập sai: tối đa 5 lần trong 5 phút cho mỗi (IP, tài khoản).
_LOGIN_FAILURES: dict[tuple[str, str], list[float]] = {}
_LOGIN_WINDOW = 300.0
_LOGIN_MAX = 5


def _too_many_failures(key: tuple[str, str]) -> bool:
    now = time.monotonic()
    recent = [t for t in _LOGIN_FAILURES.get(key, []) if now - t < _LOGIN_WINDOW]
    _LOGIN_FAILURES[key] = recent
    return len(recent) >= _LOGIN_MAX


def _record_failure(key: tuple[str, str]) -> None:
    _LOGIN_FAILURES.setdefault(key, []).append(time.monotonic())


class Leave(Payload):
    message: str = Field(min_length=1, max_length=4000)
    submitted_at: datetime | None = None
    request_approval: bool = False
    date_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    leave_type: Literal["annual", "unpaid"] | None = None
    session: Literal["full_day", "morning", "afternoon"] | None = None


class Decision(Payload):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class Attendance(Payload):
    branch: str = Field(min_length=1, max_length=32)
    date_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class JobPropose(Payload):
    message: str = Field(min_length=1, max_length=2000)


class JobConfirm(Payload):
    confirmation_id: str = Field(min_length=1, max_length=128)
    accept: bool = True


class _LazyState:
    """Trỏ tới `application.state.<name>` lúc dùng: workflow chỉ được tạo trong lifespan."""

    def __init__(self, application, name):
        self._application = application
        self._name = name

    def __getattr__(self, attr):
        return getattr(getattr(self._application.state, self._name), attr)


def create_app(
    data_dir=None,
    fixture_dir=None,
    demo=True,
    workflow_factory=None,
    schedule_factory=None,
    schedule_dir=None,
    eval_results_dir=None,
    trace_dir=None,
    agents_dir=None,
    llm=None,
    db_dir=None,
    trace_root=None,
    kb_dir=None,
    sop_retriever=_SOP_UNSET,
    sop_llm=_SOP_UNSET,
    enable_scheduler=None,
    marketing_retriever=None,
    marketing_calendar=None,
):
    """Construct local demo, with injectable workflow and schedule service for isolated HTTP tests."""
    if not demo:
        raise ValueError("Production authentication adapter is not configured.")
    has_custom_data_dir = data_dir is not None
    fixture_dir = Path(fixture_dir or ROOT / "data/hr")
    data_dir = Path(data_dir or ROOT / "var/uc03")
    # LLM bắt buộc: truyền sẵn (test) thì bỏ qua lượt gọi thử; không thì dựng từ môi trường và kiểm tra trong lifespan.
    llm_startup = LLMStartup.resolve(llm)
    active_llm = llm_startup.llm
    # Phần nghiệp vụ chỉ nhận LLM thật: provider fake/demo (chỉ có trong test) giữ đường offline có sẵn.
    offline_provider = getattr(active_llm, "provider", "") in {"fake", "demo", "mock"}
    live_llm = None if (llm is None and offline_provider) else active_llm

    def app_mode() -> str:
        return "live_llm" if llm_startup.ready else "llm_not_ready"

    resolved_schedule_dir = Path(schedule_dir or ROOT / "var")
    default_db_dir = data_dir / "_company" if has_custom_data_dir else ROOT / "var"
    resolved_db_dir = Path(db_dir or os.getenv("DB_DIR") or default_db_dir)
    employees = _load_demo_employees(fixture_dir)
    directory = EmployeeDirectory(data_dir / "hr.db", resolved_db_dir / "hr.db", fixture_dir, employees, DEMO_CODES)
    run_scheduler = (
        bool(enable_scheduler) if enable_scheduler is not None else os.getenv("OPSAGENT_ENABLE_SCHEDULER") == "1"
    )

    def _schedule_data_dir() -> Path:
        return Path(getattr(application.state.schedule, "data_dir", resolved_schedule_dir))

    def get_report_inbox():
        from opsagent.scheduler.inbox import ReportInbox

        return ReportInbox(_schedule_data_dir() / "scheduler.db")

    def _telegram_sender():
        """Kênh Telegram chỉ bật khi có `TELEGRAM_BOT_TOKEN`; thiếu hoặc lỗi cấu hình thì chỉ dùng hộp thư web."""
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            return None
        try:
            from opsagent.bot.notify import ChatMessenger, httpx_telegram_transport
            from opsagent.gateway.telegram import TelegramGateway

            return ChatMessenger(TelegramGateway(), transport=httpx_telegram_transport(token)).as_chat_sender()
        except Exception:  # noqa: BLE001 - cấu hình Telegram hỏng không được làm hỏng báo cáo trên web
            log.exception("Không dựng được kênh Telegram cho báo cáo định kỳ; chỉ gửi vào hộp thư web")
            return None

    def get_report_workflow():
        """`ReportWorkflow` dùng chung cho scheduler và nút "Chạy ngay"; dựng một lần, đóng khi tắt server."""
        if application.state.report_wf is None:
            from opsagent.graph.report import ReportWorkflow
            from opsagent.scheduler.inbox import build_report_sender
            from opsagent.scheduler.narrator import LLMNarrator

            application.state.report_wf = ReportWorkflow(
                data_dir=_schedule_data_dir(),
                db_dir=resolved_db_dir,
                narrator=LLMNarrator(live_llm) if live_llm is not None else None,
                sender=build_report_sender(get_report_inbox(), _telegram_sender()),
            )
        return application.state.report_wf

    @asynccontextmanager
    async def lifespan(application):
        # Kiểm tra LLM lúc khởi động (không phải lúc import): hard error làm app không khởi động.
        await asyncio.to_thread(llm_startup.start)  # probe chờ mạng, không chặn event loop
        try:
            async with _lifespan_body(application):
                yield
        finally:
            llm_startup.stop()

    def _warm_up_retriever() -> None:
        """Khởi tạo sẵn retriever UC-02 ở luồng nền để câu hỏi đầu tiên không phải chờ và không tranh nhau mở Chroma."""
        if os.getenv("OPSAGENT_WARMUP_RAG", "1") == "0":
            return
        import threading

        def _run() -> None:
            try:
                from opsagent.rag.tool import default_retriever

                default_retriever()
            except Exception as exc:  # noqa: BLE001 - lỗi ở đây chỉ làm mất bước làm nóng, không chặn app
                logging.getLogger("opsagent.api").info("Không làm nóng được retriever UC-02: %s", exc)

        threading.Thread(target=_run, name="rag-warmup", daemon=True).start()

    @asynccontextmanager
    async def _lifespan_body(application):
        if workflow_factory is not None:
            application.state.workflow = workflow_factory(data_dir, fixture_dir)
        else:
            from opsagent.hr.workflow import HRWorkflow

            application.state.workflow = HRWorkflow(
                data_dir, fixture_dir, llm=live_llm, company_db=resolved_db_dir / "hr.db"
            )
        directory.seed()
        _warm_up_retriever()
        if schedule_factory is not None:
            application.state.schedule = schedule_factory(resolved_schedule_dir)
        else:
            application.state.schedule = _default_schedule(resolved_schedule_dir, llm=live_llm)

        application.state.job_scheduler = None
        application.state.report_wf = None
        report_wf = None
        if run_scheduler and application.state.schedule is not None:
            from opsagent.scheduler.runner import JobScheduler

            report_wf = get_report_workflow()

            def _trigger(job_id: str, period: str, scheduled_for: datetime) -> None:
                try:
                    report_wf.trigger(job_id, period, scheduled_for)
                except Exception:  # noqa: BLE001
                    log.exception("Lỗi khi chạy job định kỳ %s kỳ %s", job_id, period)

            def _missed(job_id: str, period: str, scheduled_for: datetime) -> None:
                try:
                    report_wf.on_missed(job_id, period, scheduled_for)
                except Exception:  # noqa: BLE001
                    log.exception("Lỗi ghi nhận misfire cho job %s kỳ %s", job_id, period)

            job_scheduler = JobScheduler(resolved_schedule_dir / "scheduler.db", handler=_trigger, on_missed=_missed)
            job_scheduler.start()
            application.state.schedule.scheduler = job_scheduler
            if hasattr(application.state.schedule, "list_all_active"):
                job_scheduler.sync(application.state.schedule.list_all_active())
            application.state.job_scheduler = job_scheduler

        try:
            yield
        finally:
            if application.state.job_scheduler is not None:
                application.state.job_scheduler.shutdown(wait=False)
                application.state.job_scheduler = None
            if application.state.report_wf is not None:
                application.state.report_wf.close()
                application.state.report_wf = None
            application.state.workflow.close()

    # Ngoài chế độ dev không công khai tài liệu API (T9).
    expose_docs = os.getenv("OPSAGENT_DEV") == "1"
    application = FastAPI(
        title="Cà phê Gỗ Mộc · UC-03 demo",
        lifespan=lifespan,
        docs_url="/docs" if expose_docs else None,
        redoc_url="/redoc" if expose_docs else None,
        openapi_url="/openapi.json" if expose_docs else None,
    )
    application.state.sessions = {}

    @application.exception_handler(HRFailure)
    async def hr_failure(request, exc):
        value = exc.info.model_dump()
        status = {
            "policy_denied": 403,
            "not_found": 404,
            "validation_failed": 422,
            "tool_timeout": 504,
            "tool_error": 503,
        }.get(value["code"], 409)
        return JSONResponse(status_code=status, content={"detail": {"error": value}})

    @application.middleware("http")
    async def local_demo_guard(request, call_next):
        if request.url.hostname not in _allowed_hosts():
            return Response("Demo chỉ dùng trên localhost.", status_code=403)
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                return Response("Origin không hợp lệ.", status_code=403)
            if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
                return Response("Origin không hợp lệ.", status_code=403)
        if page_denied(request):
            page = (ROOT / "web/denied.html").read_text(encoding="utf-8")
            return HTMLResponse(page, status_code=403, headers={"Cache-Control": "no-store"})
        return await call_next(request)

    def page_denied(request: Request) -> bool:
        """Đã đăng nhập nhưng vai trò không được mở trang này (`pages` trong policy.yaml).

        Chưa đăng nhập thì trả khung trang như cũ: khung không có dữ liệu và tự chuyển tới /login.
        """
        from opsagent.policy.engine import get_engine

        engine = get_engine()
        path = request.url.path.rstrip("/")
        if request.method not in {"GET", "HEAD"} or path not in engine.pages:
            return False
        current = application.state.sessions.get(request.cookies.get(COOKIE, ""))
        if current is None:
            return False
        try:
            directory.validate_session(current)
        except HTTPException:
            return False
        return not engine.can_open(Identity(**current["identity"]), path)

    def session(request: Request):
        current = application.state.sessions.get(request.cookies.get(COOKIE, ""))
        if current is None:
            raise HTTPException(401, "Hãy đăng nhập bằng mã demo.")
        directory.validate_session(current)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            supplied = request.headers.get("x-csrf-token", "")
            if not supplied or not secrets.compare_digest(current["csrf_token"], supplied):
                raise HTTPException(403, "CSRF token không hợp lệ.")
        return current

    from opsagent.api.marketing_routes import marketing_router

    telegram_db = resolved_db_dir / "hr.db"
    telegram_links = TelegramLinks(TelegramGateway(db_path=telegram_db), telegram_db)

    def telegram_bot_username() -> str:
        username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().removeprefix("@")
        return username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else ""

    def require_telegram_credentials(request: Request, current: dict) -> None:
        if not current.get("credential_revision") and not _is_direct_local_request(request):
            raise HTTPException(403, "Hãy đăng nhập bằng mật khẩu riêng để quản lý liên kết Telegram.")

    @application.get("/api/me/telegram")
    def telegram_link_status(current: Annotated[dict, Depends(session)]):
        return {
            "linked": telegram_links.status(current["identity"]["user_id"]),
            "available": bool(telegram_bot_username()),
        }

    @application.post("/api/me/telegram/link")
    def issue_telegram_link(request: Request, response: Response, current: Annotated[dict, Depends(session)]):
        username = telegram_bot_username()
        if not username:
            raise HTTPException(503, "Chưa cấu hình tên tài khoản bot Telegram.")
        require_telegram_credentials(request, current)
        try:
            payload = telegram_links.issue(current["identity"], current["name"])
        except LinkError as exc:
            raise HTTPException(exc.status, {"code": "validation_failed", "message": str(exc)}) from exc
        response.headers["Cache-Control"] = "no-store"
        return {"url": f"https://t.me/{username}?start={payload}", "expires_in": LINK_TTL}

    @application.delete("/api/me/telegram")
    def unlink_telegram(request: Request, current: Annotated[dict, Depends(session)]):
        require_telegram_credentials(request, current)
        try:
            telegram_links.unlink(current["identity"], current["name"])
        except LinkError as exc:
            raise HTTPException(exc.status, {"code": "validation_failed", "message": str(exc)}) from exc
        return {"linked": False}

    from opsagent.api.home_routes import home_router
    from opsagent.api.transfer_routes import transfer_router

    application.include_router(transfer_router(session, resolved_db_dir))
    application.include_router(home_router(session, resolved_db_dir))
    from opsagent.api.notification_routes import notification_router
    from opsagent.api.request_routes import request_router
    from opsagent.api.search_routes import search_router

    application.include_router(
        request_router(session, resolved_db_dir, hr_workflow=_LazyState(application, "workflow"))
    )
    application.include_router(
        search_router(
            session,
            resolved_db_dir,
            hr_workflow=_LazyState(application, "workflow"),
            employees=lambda current: directory.list(current),
        )
    )

    application.include_router(
        notification_router(
            session,
            resolved_db_dir,
            hr_workflow=_LazyState(application, "workflow"),
            reports=lambda user_id: get_report_inbox().list(user_id, limit=50),
        )
    )
    application.include_router(
        marketing_router(
            session,
            db_dir=resolved_db_dir,
            llm=live_llm,
            retriever=marketing_retriever,
            calendar=marketing_calendar,
        )
    )
    application.include_router(
        cs_router(
            session,
            db_dir=resolved_db_dir,
            kb_dir=Path(kb_dir or ROOT / "data" / "kb"),
            llm=live_llm,
            trace_root=trace_dir if trace_dir is not None else trace_root,
        )
    )
    application.include_router(
        audit_router(lambda request: session(request)["identity"], trace_dir if trace_dir is not None else trace_root)
    )
    application.include_router(usage_router(lambda request: session(request)["identity"]))
    application.include_router(
        invoices_router(
            session,
            db_dir=resolved_db_dir,
            workflow_dir=resolved_db_dir / "uc04",
            llm=live_llm,
        )
    )
    application.include_router(
        sop_router(
            session,
            kb_dir=kb_dir,
            retriever=sop_retriever,
            llm=sop_llm if sop_llm is not _SOP_UNSET else live_llm,
            llm_ready=lambda: llm_startup.ready,
            trace_root=trace_dir if trace_dir is not None else trace_root,
        )
    )
    application.include_router(
        trace_router(lambda request: session(request)["identity"], trace_dir if trace_dir is not None else trace_root)
    )

    application.include_router(sales_router(session, resolved_db_dir, trace_dir or trace_root))
    application.include_router(
        workspace_router(
            session,
            root=ROOT,
            executor_factory=lambda: build_executor(
                resolved_db_dir,
                application.state.workflow,
                trace_root=trace_dir if trace_dir is not None else trace_root,
            ),
            draft_store_provider=lambda: getattr(application.state, "chat_threads", None),
        )
    )
    try:
        mount_assistant(
            application,
            session,
            llm=active_llm,
            db_dir=resolved_db_dir,
            kb_dir=Path(kb_dir or ROOT / "data/kb"),
            hr_workflow=_LazyState(application, "workflow"),
            schedule_service=_LazyState(application, "schedule"),
            llm_ready=lambda: llm_startup.ready,
            trace_dir=trace_dir if trace_dir is not None else trace_root,
            marketing_calendar=marketing_calendar,
        )
    except Exception:  # trợ lý lỗi khởi tạo không được làm hỏng phần nghiệp vụ
        logging.getLogger(__name__).exception("Không gắn được trợ lý vào /api/assistant")
        application.state.assistant_enabled = False

    @application.get("/api/workspace")
    def workspace_info():
        return {
            "assistant": bool(getattr(application.state, "assistant_enabled", False)),
            "mode": app_mode(),
            **{f"assistant_{k}": v for k, v in llm_startup.status().items()},
        }

    def result(value):
        if isinstance(value, dict) and value.get("error"):
            error = value["error"]
            code = error.get("code", "internal") if isinstance(error, dict) else "internal"
            status = {
                "policy_denied": 403,
                "not_found": 404,
                "validation_failed": 422,
                "tool_timeout": 504,
                "tool_error": 503,
            }.get(code, 409)
            raise HTTPException(status, detail=value)
        return value

    @application.get("/")
    def index():
        return RedirectResponse("/home", status_code=302)

    @application.get("/hr", response_class=HTMLResponse)
    def hr_page():
        return (ROOT / "web/hr.html").read_text(encoding="utf-8")

    @application.get("/requests", response_class=HTMLResponse)
    def requests_page():
        return (ROOT / "web/requests.html").read_text(encoding="utf-8")

    @application.get("/jobs", response_class=HTMLResponse)
    def jobs_page():
        return (ROOT / "web/jobs.html").read_text(encoding="utf-8")

    def job_result(value):
        """ScheduleResult của pause/resume/delete thành phản hồi HTTP; từ chối thì kèm lý do tiếng Việt."""
        if value.outcome == "rejected":
            status = {"not_allowed": 403, "job_not_found": 404}.get(value.reason or "", 409)
            raise HTTPException(status, detail=value.message)
        return {
            "outcome": value.outcome,
            "message": value.message,
            "job": value.job.model_dump(mode="json") if value.job else None,
        }

    @application.get("/favicon.ico", include_in_schema=False)
    def favicon():
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="8" fill="#5c3d2e"/>'
            '<path d="M9 12h11v7a5 5 0 0 1-5 5h-1a5 5 0 0 1-5-5zm11 2h2a2 2 0 0 1 0 4h-2" '
            'fill="none" stroke="#f6efe7" stroke-width="2" stroke-linecap="round"/>'
            "</svg>"
        )
        return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    @application.get("/usage", response_class=HTMLResponse)
    def usage_page():
        return (ROOT / "web/usage.html").read_text(encoding="utf-8")

    @application.get("/audit", response_class=HTMLResponse)
    def audit_page():
        return (ROOT / "web/audit.html").read_text(encoding="utf-8")

    @application.get("/agents", response_class=HTMLResponse)
    def agents_page():
        return (ROOT / "web/agents.html").read_text(encoding="utf-8")

    @application.get("/api/agents")
    def agent_team(current: Annotated[dict, Depends(session)]):
        from opsagent.api.agents_view import load_agent_team

        # Allowlist tool và tool cần duyệt là thông tin cấu hình nội bộ: chỉ giám đốc và quản trị xem.
        if current["identity"]["role"] not in {"director", "admin"}:
            raise HTTPException(403, "Chỉ giám đốc hoặc quản trị được xem cấu hình đội agent.")

        return {"agents": load_agent_team(agents_dir or ROOT / "agents")}

    @application.get("/evals", response_class=HTMLResponse)
    def evals_page():
        return (ROOT / "web/evals.html").read_text(encoding="utf-8")

    def eval_viewer(current: Annotated[dict, Depends(session)]):
        # Kết quả eval nêu cả case tấn công và lỗi nội bộ, nên chỉ giám đốc và quản trị xem.
        if current["identity"]["role"] not in {"director", "admin"}:
            raise HTTPException(403, "Chỉ giám đốc hoặc quản trị được xem dashboard eval.")
        return current

    def eval_dir():
        # `evals/` nằm ở gốc repo, không thuộc gói cài đặt `opsagent`: dashboard chỉ chạy khi khởi động từ thư mục
        # repo (đủ cho demo). Muốn đóng gói thì chuyển `evals` vào `src/`.
        from evals.run import RESULTS_DIR

        return eval_results_dir or RESULTS_DIR

    @application.get("/api/evals/runs")
    def eval_runs(viewer: Annotated[dict, Depends(eval_viewer)]):
        from evals import dashboard

        return {"runs": dashboard.list_runs(eval_dir())}

    @application.get("/api/evals/compare")
    def eval_compare(base: str, current: Annotated[str, Query()], viewer: Annotated[dict, Depends(eval_viewer)]):
        from evals import dashboard

        result = dashboard.compare_runs(base, current, eval_dir())
        if result is None:
            raise HTTPException(404, "Không tìm thấy lần chạy để so sánh.")
        return result

    @application.get("/api/evals/runs/{run_id}")
    def eval_run(run_id: str, viewer: Annotated[dict, Depends(eval_viewer)]):
        from evals import dashboard

        run = dashboard.load_run(run_id, eval_dir())
        if run is None:
            raise HTTPException(404, "Không tìm thấy lần chạy.")
        return run

    @application.get("/api/jobs")
    def list_jobs(current: Annotated[dict, Depends(session)]):
        return {"jobs": application.state.schedule.list_jobs(Identity(**current["identity"]))}

    @application.post("/api/jobs/propose")
    def propose_job(payload: JobPropose, current: Annotated[dict, Depends(session)]):
        ident = Identity(**current["identity"])
        verdict = hooks.check_resource(
            ident, "scheduler.job", "create", run_id=f"sch_prop_{uuid.uuid4().hex[:8]}", tool="api:jobs_propose"
        )
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "scheduler.job"))
        with audit.via_context("manual"):
            res = application.state.schedule.propose(ident, payload.message)
        return res.model_dump(mode="json")

    @application.post("/api/jobs/confirm")
    def confirm_job(payload: JobConfirm, current: Annotated[dict, Depends(session)]):
        ident = Identity(**current["identity"])
        verdict = hooks.check_resource(
            ident, "scheduler.job", "create", run_id=f"sch_conf_{uuid.uuid4().hex[:8]}", tool="api:jobs_confirm"
        )
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "scheduler.job"))
        with audit.via_context("manual"):
            res = application.state.schedule.confirm(ident, payload.confirmation_id, accept=payload.accept)
        if (
            res.outcome == "saved"
            and res.job is not None
            and res.job.status == "active"
            and application.state.job_scheduler is not None
        ):
            application.state.job_scheduler.register(res.job)
        return res.model_dump(mode="json")

    @application.get("/api/jobs/{job_id}/runs")
    def job_runs(job_id: str, current: Annotated[dict, Depends(session)]):
        runs = application.state.schedule.list_runs(Identity(**current["identity"]), job_id)
        if runs is None:
            raise HTTPException(404, "Không tìm thấy job hoặc bạn không có quyền xem.")
        return {"runs": runs}

    @application.post("/api/jobs/{job_id}/run")
    def run_job_now(job_id: str, current: Annotated[dict, Depends(session)]):
        """Chạy ngay kỳ hiện tại của một job đang hoạt động; kỳ đã gửi thì bỏ qua, không gửi lại."""
        from opsagent.scheduler import cron as cronlib

        ident = Identity(**current["identity"])
        store = getattr(application.state.schedule, "store", None)
        job = store.get(job_id) if store is not None else None
        if job is None or (ident.user_id != job.owner.user_id and ident.role != "director"):
            raise HTTPException(404, "Không tìm thấy job hoặc bạn không có quyền chạy.")
        if job.status != "active":
            raise HTTPException(409, "Chỉ chạy được job đang hoạt động (không phải tạm dừng hoặc chờ duyệt).")
        now = datetime.now(cronlib.TZ)
        period = cronlib.period_for(job.cron, now)
        # Thao tác tay: kỳ đã `failed` được chạy lại để gửi nốt người chưa nhận; người đã nhận không bị gửi lại.
        outcome = get_report_workflow().trigger(job_id, period, now, retry_failed=True)
        message = {
            "sent": "Đã gửi báo cáo kỳ " + period + ". Xem ở mục Báo cáo đã nhận.",
            "skipped_duplicate": "Kỳ " + period + " đã gửi rồi nên không gửi lại.",
            "failed": "Gửi chưa trọn vẹn: " + (outcome.detail or "xem lịch sử chạy"),
            "locked": "Kỳ này đang được một tiến trình khác xử lý.",
            "paused": "Job đã tự tạm dừng vì có người không còn làm việc: " + (outcome.detail or ""),
        }.get(outcome.status, "Kết quả: " + outcome.status)
        return {"status": outcome.status, "period": period, "run_id": outcome.run_id, "message": message}

    @application.get("/api/reports/inbox")
    def reports_inbox(current: Annotated[dict, Depends(session)]):
        """Báo cáo định kỳ đã gửi cho chính người đang đăng nhập."""
        return {"reports": get_report_inbox().list(current["identity"]["user_id"])}

    @application.post("/api/jobs/{job_id}/pause")
    def pause_job(job_id: str, current: Annotated[dict, Depends(session)]):
        with audit.via_context("manual"):
            return job_result(application.state.schedule.pause(Identity(**current["identity"]), job_id))

    @application.post("/api/jobs/{job_id}/resume")
    def resume_job(job_id: str, current: Annotated[dict, Depends(session)]):
        with audit.via_context("manual"):
            return job_result(application.state.schedule.resume(Identity(**current["identity"]), job_id))

    @application.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str, current: Annotated[dict, Depends(session)]):
        with audit.via_context("manual"):
            return job_result(application.state.schedule.delete(Identity(**current["identity"]), job_id))

    @application.get("/api/login/accounts")
    def login_accounts(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        records, accounts = directory.snapshot()
        local = _is_direct_local_request(request)
        configured_password = os.environ.get("OPSAGENT_DEMO_PASSWORD", "")
        demo_autofill = local and configured_password in {"", DEMO_PASSWORD_DEFAULT}
        return [
            {
                "code": code,
                "employee_id": employee_id,
                "name": records[employee_id]["name"],
                "branch": records[employee_id]["branch"],
                "legacy": employee_id not in accounts,
                "quick": local and employee_id not in accounts,
                **({"demo_password": DEMO_PASSWORD_DEFAULT} if demo_autofill and employee_id not in accounts else {}),
            }
            for code, employee_id in directory.login_entries(records, accounts).items()
            if local or employee_id not in accounts
        ]

    @application.get("/api/hr/employees")
    def list_staff(current: Annotated[dict, Depends(session)]):
        return directory.list(current)

    @application.post("/api/hr/employees", status_code=201)
    def create_staff(payload: EmployeeForm, current: Annotated[dict, Depends(session)]):
        return directory.save(current, form=payload)

    @application.put("/api/hr/employees/{employee_id}")
    def update_staff(employee_id: str, payload: EmployeeForm, current: Annotated[dict, Depends(session)]):
        return directory.save(current, employee_id, payload, schedule_dir=_schedule_data_dir())

    @application.delete("/api/hr/employees/{employee_id}")
    def remove_staff(employee_id: str, current: Annotated[dict, Depends(session)]):
        return directory.save(current, employee_id, schedule_dir=_schedule_data_dir())

    @application.post("/api/login")
    def login(payload: Login, request: Request, response: Response):
        records, accounts = directory.snapshot()
        employee_id = directory.login_entries(records, accounts).get(payload.code.strip().lower())
        if employee_id is None:
            raise HTTPException(401, "Tên đăng nhập hoặc mật khẩu không đúng.")
        employee = records[employee_id]
        account = accounts.get(employee_id)
        is_local = _is_direct_local_request(request)
        key = (request.client.host if request.client else "", employee_id)
        if _too_many_failures(key):
            raise HTTPException(429, "Đăng nhập sai quá nhiều lần, thử lại sau vài phút.")
        if account:
            valid = matches_password(account, payload.password)
        elif payload.password is None:
            valid = is_local
        else:
            configured = os.environ.get("OPSAGENT_DEMO_PASSWORD", "")
            expected = configured or DEMO_PASSWORD_DEFAULT
            valid = (bool(configured) or is_local) and secrets.compare_digest(
                payload.password.encode(), expected.encode()
            )
        if not valid:
            _record_failure(key)
            raise HTTPException(401, "Tên đăng nhập hoặc mật khẩu không đúng.")
        old = request.cookies.get(COOKIE)
        application.state.sessions.pop(old, None)
        token = secrets.token_urlsafe(32)
        current = {
            "identity": {
                "user_id": employee_id,
                "department": employee["department"],
                "role": employee["role"],
                "branch": employee["branch"],
                "channel": "web",
                "channel_user_id": secrets.token_urlsafe(16),
            },
            "name": employee["name"],
            "csrf_token": secrets.token_urlsafe(32),
        }
        application.state.sessions[token] = current | {"credential_revision": account["revision"] if account else 0}
        response.set_cookie(
            COOKIE,
            token,
            httponly=True,
            samesite="strict",
            path="/",
            secure=os.environ.get("OPSAGENT_COOKIE_SECURE") == "1",
        )
        return {**current, "mode": app_mode()}

    @application.get("/api/me")
    def me(current: Annotated[dict, Depends(session)]):
        shown = {k: v for k, v in current.items() if k != "credential_revision"}
        # `today` là ngày nghiệp vụ mà trợ lý đang dùng; giao diện lấy theo để hai bên không lệch ngày
        return shown | {"mode": app_mode(), "today": current_date().isoformat()}

    @application.post("/api/logout")
    def logout(request: Request, response: Response, current: Annotated[dict, Depends(session)]):
        application.state.sessions.pop(request.cookies.get(COOKIE), None)
        response.delete_cookie(COOKIE, path="/")
        return {"logged_out": True}

    @application.post("/api/leave")
    def leave(payload: Leave, current: Annotated[dict, Depends(session)]):
        submitted = payload.submitted_at or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
        if submitted.tzinfo is None:
            raise HTTPException(422, "submitted_at phải có múi giờ.")
        form_data = {
            k: v
            for k, v in (
                ("date_from", payload.date_from),
                ("date_to", payload.date_to),
                ("leave_type", payload.leave_type),
                ("session", payload.session),
            )
            if v is not None
        }
        with audit.via_context("manual"):
            return result(
                application.state.workflow.review(
                    current["identity"],
                    payload.message,
                    submitted.isoformat(),
                    request_approval=payload.request_approval,
                    form=form_data or None,
                )
            )

    @application.get("/api/approvals")
    def approvals(current: Annotated[dict, Depends(session)]):
        out = result(application.state.workflow.approvals(current["identity"]))
        if isinstance(out, list):
            for item in out:
                if isinstance(item, dict):
                    apr_uid = str(item.get("approver_user_id") or "")
                    req_uid = str(item.get("requested_by") or "")
                    if apr_uid and apr_uid in employees:
                        item.setdefault("approver_name", employees[apr_uid].get("name", ""))
                    if req_uid and req_uid in employees:
                        item.setdefault("requested_by_name", employees[req_uid].get("name", ""))
        return out

    @application.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: str, payload: Decision, current: Annotated[dict, Depends(session)]):
        with audit.via_context("manual"):  # người bấm Duyệt/Từ chối trên web
            return result(
                application.state.workflow.resume(
                    current["identity"],
                    approval_id,
                    payload.decision,
                    payload.note,
                )
            )

    @application.post("/api/attendance")
    def attendance(payload: Attendance, current: Annotated[dict, Depends(session)]):
        try:
            start = datetime.fromisoformat(payload.date_from).date()
            end = datetime.fromisoformat(payload.date_to).date()
        except ValueError as exc:
            raise HTTPException(422, "Ngày không hợp lệ.") from exc
        if start > end or (end - start).days > 366:
            raise HTTPException(422, "Khoảng ngày không hợp lệ hoặc quá 366 ngày.")
        with audit.via_context("manual"):
            return result(
                application.state.workflow.attendance(
                    current["identity"],
                    payload.branch,
                    payload.date_from,
                    payload.date_to,
                )
            )

    return application


app = create_app()
