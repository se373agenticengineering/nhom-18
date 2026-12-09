"""Local, fictional UC-03 demo. Run with uvicorn on 127.0.0.1 only.

The demo codes are public test identities, not production authentication.
Business requests cannot supply an Identity; it comes from a server session.
"""

import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from opsagent.api.audit_routes import audit_router
from opsagent.core.schemas import Identity
from opsagent.hr.schemas import HRFailure

ROOT = Path(__file__).resolve().parents[3]
COOKIE = "gomoc_demo_session"
DEMO_CODES = {
    "nhanvien-012": "emp_012",
    "nhanvien-014": "emp_014",
    "nhanvien-015": "emp_015",
    "quanly-q1": "emp_011",
    "quanly-kho": "emp_009",
    "nhansu": "emp_002",
    "giamdoc": "emp_001",
}


def _default_schedule(data_dir, llm=None):
    from opsagent.scheduler.service import ScheduleService

    return ScheduleService(data_dir, llm=llm)


def _resolve_live_llm():
    if os.environ.get("OPSAGENT_LIVE_LLM") != "1":
        return None
    from opsagent.core.llm import get_llm

    if os.getenv("LLM_API_KEY") or os.getenv("LLM_PROVIDER") in {"local", "fake"}:
        return get_llm()
    return None


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    code: str = Field(min_length=1, max_length=64)


class Leave(Payload):
    message: str = Field(min_length=1, max_length=4000)
    submitted_at: datetime | None = None
    request_approval: bool = False


class Decision(Payload):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class Attendance(Payload):
    branch: str = Field(min_length=1, max_length=32)
    date_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


def create_app(
    data_dir=None,
    fixture_dir=None,
    demo=True,
    workflow_factory=None,
    schedule_factory=None,
    schedule_dir=None,
    eval_results_dir=None,
    agents_dir=None,
    llm=None,
):
    """Construct local demo, with injectable workflow and schedule service for isolated HTTP tests."""
    if not demo:
        raise ValueError("Production authentication adapter is not configured.")
    fixture_dir = Path(fixture_dir or ROOT / "data/hr")
    data_dir = Path(data_dir or ROOT / "var/uc03")
    employees = {e["employee_id"]: e for e in json.loads((fixture_dir / "employees.json").read_text(encoding="utf-8"))}
    active_llm = llm if llm is not None else (_resolve_live_llm() if workflow_factory is None else None)
    app_mode = "live_llm" if active_llm is not None else "offline_rule_engine_demo"

    @asynccontextmanager
    async def lifespan(application):
        if workflow_factory is not None:
            application.state.workflow = workflow_factory(data_dir, fixture_dir)
        else:
            from opsagent.hr.workflow import HRWorkflow

            application.state.workflow = HRWorkflow(data_dir, fixture_dir, llm=active_llm)
        if schedule_factory is not None:
            application.state.schedule = schedule_factory(schedule_dir or ROOT / "var")
        else:
            application.state.schedule = _default_schedule(schedule_dir or ROOT / "var", llm=active_llm)
        yield
        application.state.workflow.close()

    application = FastAPI(title="Cà phê Gỗ Mộc · UC-03 demo", lifespan=lifespan)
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
        if request.url.hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
            return Response("Demo chỉ dùng trên localhost.", status_code=403)
        origin = request.headers.get("origin")
        if origin:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                return Response("Origin không hợp lệ.", status_code=403)
            if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
                return Response("Origin không hợp lệ.", status_code=403)
        return await call_next(request)

    def session(request: Request):
        current = application.state.sessions.get(request.cookies.get(COOKIE, ""))
        if current is None:
            raise HTTPException(401, "Hãy đăng nhập bằng mã demo.")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            supplied = request.headers.get("x-csrf-token", "")
            if not supplied or not secrets.compare_digest(current["csrf_token"], supplied):
                raise HTTPException(403, "CSRF token không hợp lệ.")
        return current

    application.include_router(audit_router(lambda request: session(request)["identity"]))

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

    @application.get("/", response_class=HTMLResponse)
    def index():
        return (ROOT / "web/uc03.html").read_text(encoding="utf-8")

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

    @application.get("/api/jobs/{job_id}/runs")
    def job_runs(job_id: str, current: Annotated[dict, Depends(session)]):
        runs = application.state.schedule.list_runs(Identity(**current["identity"]), job_id)
        if runs is None:
            raise HTTPException(404, "Không tìm thấy job hoặc bạn không có quyền xem.")
        return {"runs": runs}

    @application.post("/api/jobs/{job_id}/pause")
    def pause_job(job_id: str, current: Annotated[dict, Depends(session)]):
        return job_result(application.state.schedule.pause(Identity(**current["identity"]), job_id))

    @application.post("/api/jobs/{job_id}/resume")
    def resume_job(job_id: str, current: Annotated[dict, Depends(session)]):
        return job_result(application.state.schedule.resume(Identity(**current["identity"]), job_id))

    @application.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str, current: Annotated[dict, Depends(session)]):
        return job_result(application.state.schedule.delete(Identity(**current["identity"]), job_id))

    @application.post("/api/login")
    def login(payload: Login, request: Request, response: Response):
        employee_id = DEMO_CODES.get(payload.code)
        employee = employees.get(employee_id)
        if employee is None or employee.get("status") != "active":
            raise HTTPException(401, "Mã demo không hợp lệ.")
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
        application.state.sessions[token] = current
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", path="/")
        return {**current, "mode": app_mode}

    @application.get("/api/me")
    def me(current: Annotated[dict, Depends(session)]):
        return {**current, "mode": app_mode}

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
        return result(
            application.state.workflow.review(
                current["identity"],
                payload.message,
                submitted.isoformat(),
                request_approval=payload.request_approval,
            )
        )

    @application.get("/api/approvals")
    def approvals(current: Annotated[dict, Depends(session)]):
        return result(application.state.workflow.approvals(current["identity"]))

    @application.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: str, payload: Decision, current: Annotated[dict, Depends(session)]):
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
