"""Local, fictional UC-03 demo. Run with uvicorn on 127.0.0.1 only.

The demo codes are public test identities, not production authentication.
Business requests cannot supply an Identity; it comes from a server session.
"""

import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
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
    "ketoan": "emp_005",
    "ketoantruong": "emp_004",
    "giamdoc": "emp_001",
    "quantri": "emp_admin",
}


def _default_schedule(data_dir):
    try:
        from opsagent.scheduler.service import ScheduleService

        return ScheduleService(data_dir)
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


class JobPropose(Payload):
    message: str = Field(min_length=1, max_length=2000)


class JobConfirm(Payload):
    confirmation_id: str = Field(min_length=1, max_length=128)


class SopQuestion(Payload):
    question: str = Field(min_length=1, max_length=2000)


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
):
    """Construct local demo, with injectable workflow and schedule service for isolated HTTP tests."""
    if not demo:
        raise ValueError("Production authentication adapter is not configured.")
    custom_fixture = fixture_dir is not None
    fixture_dir = Path(fixture_dir or ROOT / "data/hr")
    data_dir = Path(data_dir or ROOT / "var/uc03")
    employees = {e["employee_id"]: e for e in json.loads((fixture_dir / "employees.json").read_text(encoding="utf-8"))}
    company_emp_file = ROOT / "data/company/employees.json"
    if company_emp_file.is_file():
        for e in json.loads(company_emp_file.read_text(encoding="utf-8")):
            employees.setdefault(e["employee_id"], e)
    employees.setdefault(
        "emp_admin",
        {
            "employee_id": "emp_admin",
            "name": "Quản trị hệ thống (Demo)",
            "department": "ops",
            "role": "admin",
            "branch": "hq",
            "status": "active",
        },
    )

    @asynccontextmanager
    async def lifespan(application):
        factory = workflow_factory
        if factory is None:
            from opsagent.hr.workflow import HRWorkflow

            factory = HRWorkflow
        application.state.workflow = factory(data_dir, fixture_dir)
        if not custom_fixture and hasattr(application.state.workflow, "repository"):
            application.state.workflow.repository.sync_company_data(ROOT / "data/company")
        application.state.schedule = (schedule_factory or _default_schedule)(schedule_dir or ROOT / "var")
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

    @application.get("/web/shared.css")
    def shared_css():
        return PlainTextResponse((ROOT / "web/shared.css").read_text(encoding="utf-8"), media_type="text/css")

    @application.get("/web/shared.js")
    def shared_js():
        return PlainTextResponse(
            (ROOT / "web/shared.js").read_text(encoding="utf-8"), media_type="application/javascript"
        )

    @application.get("/invoices", response_class=HTMLResponse)
    def invoices_page():
        return (ROOT / "web/invoices.html").read_text(encoding="utf-8")

    @application.get("/api/invoices/samples")
    def invoice_samples(current: Annotated[dict, Depends(session)]):
        inv_dir = ROOT / "data/invoices"
        files = []
        if inv_dir.is_dir():
            for p in sorted(inv_dir.iterdir()):
                if p.is_file() and p.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg"}:
                    files.append({"name": p.name, "size": p.stat().st_size})
        return {"samples": files}

    @application.post("/api/invoices/reconcile")
    async def reconcile_invoice_endpoint(
        current: Annotated[dict, Depends(session)],
        file: Annotated[UploadFile | None, File()] = None,
        sample_name: Annotated[str | None, Form()] = None,
        po_no: Annotated[str | None, Form()] = None,
    ):
        ident = Identity(**current["identity"])
        if ident.department != "finance" and ident.role != "director":
            raise HTTPException(403, "Chỉ phòng Tài chính (finance) hoặc Giám đốc được đối chiếu hoá đơn.")

        import tempfile

        from opsagent.finance.ocr import ALLOWED_EXTENSIONS, MAX_FILE_SIZE_BYTES, ocr_invoice
        from opsagent.finance.workflow import FinanceWorkflow

        clean_po = (po_no or "").strip() or None
        var_dir = ROOT / "var"
        if not (var_dir / "ledger.db").is_file() or not (var_dir / "approvals.db").is_file():
            from scripts.seed import seed

            seed(output=var_dir)

        tmp_cleanup: Path | None = None
        if file is not None and file.filename:
            ext = Path(file.filename).suffix.lower()
            if ext not in ALLOWED_EXTENSIONS:
                raise HTTPException(422, f"Định dạng '{ext}' không được hỗ trợ. Chỉ nhận PDF, PNG, JPG.")
            raw_bytes = await file.read()
            if len(raw_bytes) > MAX_FILE_SIZE_BYTES:
                raise HTTPException(422, "Kích thước tệp vượt quá giới hạn 10 MB.")
            with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tf:
                tf.write(raw_bytes)
                target_path = Path(tf.name)
                tmp_cleanup = target_path
        elif sample_name:
            candidate = (ROOT / "data/invoices" / Path(sample_name).name).resolve()
            if not candidate.is_file() or candidate.parent != (ROOT / "data/invoices").resolve():
                raise HTTPException(404, "Không tìm thấy hoá đơn mẫu.")
            target_path = candidate
        else:
            raise HTTPException(422, "Vui lòng chọn tệp hoá đơn hoặc chọn hoá đơn mẫu.")

        wf = FinanceWorkflow(
            var_dir / "uc04",
            ledger_db=var_dir / "ledger.db",
            approvals_db=var_dir / "approvals.db",
            audit_path=ROOT / "audit/audit.jsonl",
        )
        try:
            proc_yaml = ROOT / "data/company/procurement.yaml"
            if proc_yaml.is_file():
                wf.repository.sync_procurement_yaml(proc_yaml)
            run_res = wf.run(ident, target_path, po_no=clean_po)
            snap = wf.graph.get_state(wf._config(run_res["run_id"]))
            vals = snap.values or {}
            ocr_res = ocr_invoice(ident, target_path, run_id=run_res["run_id"], audit_path=ROOT / "audit/audit.jsonl")
            return {
                **run_res,
                "invoice": vals.get("invoice"),
                "raw_text": ocr_res.get("untrusted_text") or ocr_res.get("raw_text") or "",
            }
        finally:
            wf.close()
            if tmp_cleanup is not None and tmp_cleanup.exists():
                tmp_cleanup.unlink(missing_ok=True)

    @application.get("/sop", response_class=HTMLResponse)
    def sop_page():
        return (ROOT / "web/sop.html").read_text(encoding="utf-8")

    @application.post("/api/sop/ask")
    def sop_ask(payload: SopQuestion, current: Annotated[dict, Depends(session)]):
        import os

        from opsagent.core.llm import get_llm
        from opsagent.rag.answer import answer_question
        from opsagent.rag.retriever import HybridRetriever

        ident = Identity(**current["identity"])
        os.environ.setdefault("EMBEDDING_MODEL", "hash")
        retriever = HybridRetriever.from_kb(ROOT / "data/kb")
        llm = get_llm()
        ans = answer_question(payload.question, ident, retriever, llm=llm)
        return ans.model_dump(mode="json")

    @application.get("/jobs", response_class=HTMLResponse)
    def jobs_page():
        return (ROOT / "web/jobs.html").read_text(encoding="utf-8")

    @application.post("/api/jobs/propose")
    def propose_job(payload: JobPropose, current: Annotated[dict, Depends(session)]):
        res = application.state.schedule.propose(Identity(**current["identity"]), payload.message)
        return {
            "outcome": res.outcome,
            "reason": res.reason,
            "message": res.message,
            "confirmation_id": res.confirmation_id,
            "job": res.job.model_dump(mode="json") if res.job else None,
            "approval": res.approval.model_dump(mode="json") if getattr(res, "approval", None) else None,
        }

    @application.post("/api/jobs/confirm")
    def confirm_job(payload: JobConfirm, current: Annotated[dict, Depends(session)]):
        res = application.state.schedule.confirm(Identity(**current["identity"]), payload.confirmation_id)
        if res.outcome == "rejected":
            status = {"not_allowed": 403, "confirmation_not_found": 404}.get(res.reason or "", 409)
            raise HTTPException(status, detail=res.message)
        return {
            "outcome": res.outcome,
            "reason": res.reason,
            "message": res.message,
            "job": res.job.model_dump(mode="json") if res.job else None,
            "approval": res.approval.model_dump(mode="json") if getattr(res, "approval", None) else None,
        }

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

    @application.get("/audit", response_class=HTMLResponse)
    def audit_page():
        return (ROOT / "web/audit.html").read_text(encoding="utf-8")

    from opsagent.api.trace_routes import trace_router

    application.include_router(trace_router(lambda request: session(request)["identity"], trace_dir))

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

    effective_codes = {
        **{f"demo-{emp_id}": emp_id for emp_id in employees if emp_id not in set(DEMO_CODES.values())},
        **DEMO_CODES,
    }

    @application.get("/api/demo-accounts")
    def demo_accounts():
        reverse_codes = {emp_id: code for code, emp_id in effective_codes.items()}
        accounts = []
        for emp_id in sorted(employees):
            emp = employees[emp_id]
            if emp.get("status") != "active":
                continue
            accounts.append(
                {
                    "code": reverse_codes.get(emp_id, f"demo-{emp_id}"),
                    "user_id": emp_id,
                    "name": emp["name"],
                    "department": emp["department"],
                    "role": emp["role"],
                    "branch": emp["branch"],
                }
            )
        return {"accounts": accounts}

    @application.post("/api/login")
    def login(payload: Login, request: Request, response: Response):
        employee_id = effective_codes.get(payload.code)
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
        return {**current, "mode": "offline_rule_engine_demo"}

    @application.get("/api/me")
    def me(current: Annotated[dict, Depends(session)]):
        return {**current, "mode": "offline_rule_engine_demo"}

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
