"""API router cho màn hình CSKH & Hộp thư nhiều lượt (/cs, UC-11)."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opsagent.core.schemas import ErrorInfo, Identity, Subtask, SubtaskResult, now_vn
from opsagent.cs.policy_catalog import load_inbox_items, to_email_message
from opsagent.cs.schemas import EmailMessage
from opsagent.cs.state import CaseVersionConflictError
from opsagent.cs.workflow import CSWorkflow, DraftValidationError
from opsagent.mcp.crm_mcp import CrmTools
from opsagent.mcp.inventory_mcp import InventoryTools
from opsagent.policy import audit, hooks
from opsagent.policy.messages import denial_message

ROOT = Path(__file__).resolve().parents[3]


class ProcessEmailBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_id: str | None = Field(default=None, max_length=64)
    thread_id: str | None = Field(default=None, max_length=128)
    sender_name: str = Field(default="", max_length=120)
    sender_email: str = Field(default="", max_length=160)
    customer_id: str | None = Field(default=None, max_length=64)
    branch_hint: str | None = Field(default=None, max_length=32)
    subject: str = Field(default="", max_length=240)
    body: str = Field(default="", max_length=6000)
    force_compact: bool = False


class FollowupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    received_at: str | None = Field(default=None, max_length=64)
    force_compact: bool = False


class MarkSentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=8000)
    mark_resolved: bool = False


def make_orchestrated_handoff_dispatcher(
    db_dir: Path,
    *,
    audit_path: Path | str | None = None,
    run_id_prefix: str = "run_cs_ho",
):
    """Giao việc chuyển phòng ban (`sales` / `ops`) qua `check_dispatch` (tầng 1) + MCP server (tầng 2)."""
    crm = CrmTools(db_dir, audit_path=audit_path)
    inventory = InventoryTools(db_dir, audit_path=audit_path)

    def dispatch(subtask: Subtask, identity: Identity) -> SubtaskResult:
        rid = f"{run_id_prefix}_{uuid4().hex[:8]}"
        verdict = hooks.check_dispatch(identity, subtask, run_id=rid, audit_path=audit_path)
        if not verdict.allowed:
            msg = denial_message(verdict.reason, f"{subtask.department}.{subtask.action}")
            return SubtaskResult(
                subtask_id=subtask.id,
                department=subtask.department,
                status="failed",
                summary=msg,
                error=ErrorInfo(code="policy_denied", message=msg, retryable=False),
            )
        if subtask.department == "sales" and subtask.action == "search_customer":
            query = str(subtask.inputs.get("query") or "cust").strip()
            res = crm.call("search_customer", identity, run_id=rid, query=query)
            if "error" in res:
                err = ErrorInfo(**res["error"])
                return SubtaskResult(
                    subtask_id=subtask.id,
                    department="sales",
                    status="failed",
                    summary=err.message,
                    error=err,
                )
            rows = res.get("customers") or []
            summary = f"Sales đã tra cứu {len(rows)} hồ sơ CRM cho yêu cầu sỉ."
            return SubtaskResult(
                subtask_id=subtask.id,
                department="sales",
                status="done",
                summary=summary,
                output={"customers": rows, "count": len(rows)},
            )
        if subtask.department == "ops" and subtask.action == "get_stock":
            sku = str(subtask.inputs.get("sku") or "paper_cup_medium")
            branch = str(subtask.inputs.get("branch") or "q1")
            res = inventory.call("get_stock", identity, run_id=rid, sku=sku, branch=branch)
            if "error" in res:
                err = ErrorInfo(**res["error"])
                return SubtaskResult(
                    subtask_id=subtask.id,
                    department="ops",
                    status="failed",
                    summary=(
                        f"Kiểm tra tồn kho {sku} ({branch}) thất bại ({err.code}): "
                        f"{err.message}. Chưa chuyển được sang Ops."
                    ),
                    error=err,
                )
            stocks = res.get("stocks") or []
            qty = stocks[0].get("quantity") if stocks else None
            return SubtaskResult(
                subtask_id=subtask.id,
                department="ops",
                status="done",
                summary=f"Ops đã kiểm tra tồn kho {sku} tại {branch}: {qty}.",
                output={"sku": sku, "branch": branch, "stocks": stocks},
            )
        return SubtaskResult(
            subtask_id=subtask.id,
            department=subtask.department,
            status="done",
            summary=f"Đã chuyển việc sang {subtask.department}.{subtask.action}.",
        )

    return dispatch


def _require_cs_access(
    identity: Identity,
    resource: str,
    action: str,
    *,
    run_id: str,
    audit_path: Path | str | None,
) -> None:
    verdict = hooks.check_resource(
        identity,
        resource,
        action,
        run_id=run_id,
        tool=f"api:{resource}",
        audit_path=audit_path,
    )
    if not verdict.allowed:
        raise HTTPException(
            403,
            {"code": "policy_denied", "message": denial_message(verdict.reason, resource)},
        )


def cs_router(
    session: Callable[[Request], dict],
    *,
    db_dir: Path,
    kb_dir: Path,
    llm: Any = None,
    trace_root: Path | str | None = None,
    audit_path: Path | str | None = None,
) -> APIRouter:
    """Router cho `/api/cs/*` dùng chung `CSWorkflow` và RBAC `cs.*`."""
    router = APIRouter()
    resolved_audit = Path(audit_path) if audit_path is not None else db_dir / "audit.jsonl"
    workflow = CSWorkflow(
        data_dir=db_dir / "uc11",
        db_dir=db_dir,
        kb_dir=kb_dir,
        llm=llm,
        audit_path=resolved_audit,
        trace_root=trace_root,
    )
    dispatcher = make_orchestrated_handoff_dispatcher(db_dir, audit_path=resolved_audit)

    def _ident(current: dict) -> Identity:
        return Identity(**current["identity"])

    @router.get("/api/cs/inbox")
    def list_inbox(current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        _require_cs_access(ident, "cs.inbox", "read", run_id=f"api_cs_in_{uuid4().hex[:8]}", audit_path=resolved_audit)
        items = load_inbox_items(ROOT / "data" / "cs" / "inbox.json")
        return {"items": items, "count": len(items)}

    @router.get("/api/cs/cases")
    def list_cases(current: Annotated[dict, Depends(session)], status: str | None = None) -> dict[str, Any]:
        ident = _ident(current)
        _require_cs_access(ident, "cs.case", "read", run_id=f"api_cs_ls_{uuid4().hex[:8]}", audit_path=resolved_audit)
        cases = workflow.list_cases(status=status)
        return {"cases": [c.model_dump() for c in cases], "count": len(cases)}

    @router.get("/api/cs/cases/{case_id}")
    def get_case(case_id: str, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        _require_cs_access(ident, "cs.case", "read", run_id=f"api_cs_get_{uuid4().hex[:8]}", audit_path=resolved_audit)
        case = workflow.get_case(case_id)
        if case is None:
            raise HTTPException(404, {"code": "not_found", "message": "Không tìm thấy case CSKH."})
        return {"case": case.model_dump()}

    @router.post("/api/cs/process")
    def process_email(body: ProcessEmailBody, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        rid = f"run_cs_{uuid4().hex[:10]}"
        _require_cs_access(ident, "cs.case", "write", run_id=rid, audit_path=resolved_audit)
        if body.email_id:
            items = {it["email_id"]: it for it in workflow.read_inbox()}
            if body.email_id not in items:
                raise HTTPException(404, {"code": "not_found", "message": f"Không có email {body.email_id}."})
            email = to_email_message(items[body.email_id])
        else:
            if not body.body.strip():
                raise HTTPException(
                    422, {"code": "validation_failed", "message": "Nội dung email không được để trống."}
                )
            email = EmailMessage(
                email_id=f"mail_web_{uuid4().hex[:8]}",
                thread_id=body.thread_id or f"cs_web_{uuid4().hex[:8]}",
                sender_name=body.sender_name.strip() or "Khách hàng",
                sender_email=body.sender_email.strip() or "guest@example.com",
                customer_id=body.customer_id or None,
                branch_hint=body.branch_hint or None,
                subject=body.subject.strip() or "Yêu cầu CSKH",
                body=body.body.strip(),
                received_at=now_vn().isoformat(),
            )
        try:
            result = workflow.process_email(
                ident,
                email,
                run_id=rid,
                dispatch_handoff=dispatcher,
                force_compact=body.force_compact,
            )
        except CaseVersionConflictError as exc:
            raise HTTPException(409, {"code": exc.code, "message": str(exc)}) from exc
        return result.model_dump()

    @router.post("/api/cs/cases/{case_id}/reply")
    def reply_case(case_id: str, body: FollowupBody, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        rid = f"run_cs_{uuid4().hex[:10]}"
        _require_cs_access(ident, "cs.case", "write", run_id=rid, audit_path=resolved_audit)
        try:
            result = workflow.reply_followup(
                ident,
                case_id,
                body.message,
                received_at=body.received_at,
                dispatch_handoff=dispatcher,
                force_compact=body.force_compact,
                run_id=rid,
            )
        except KeyError as exc:
            raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc
        except CaseVersionConflictError as exc:
            raise HTTPException(409, {"code": exc.code, "message": str(exc)}) from exc
        return result.model_dump()

    @router.post("/api/cs/cases/{case_id}/compact")
    def compact_case(case_id: str, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        rid = f"run_cs_{uuid4().hex[:10]}"
        _require_cs_access(ident, "cs.case", "write", run_id=rid, audit_path=resolved_audit)
        try:
            return workflow.compact_case(ident, case_id, run_id=rid)
        except KeyError as exc:
            raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc
        except CaseVersionConflictError as exc:
            raise HTTPException(409, {"code": exc.code, "message": str(exc)}) from exc

    @router.post("/api/cs/cases/{case_id}/mark-sent")
    def mark_case_sent(case_id: str, body: MarkSentBody, current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        ident = _ident(current)
        rid = f"run_cs_sent_{uuid4().hex[:10]}"
        with audit.via_context("manual"):
            _require_cs_access(ident, "cs.case", "write", run_id=rid, audit_path=resolved_audit)
            try:
                state = workflow.mark_sent(
                    ident,
                    case_id,
                    body.content,
                    run_id=rid,
                    mark_resolved=body.mark_resolved,
                )
            except KeyError as exc:
                raise HTTPException(404, {"code": "not_found", "message": str(exc)}) from exc
            except DraftValidationError as exc:
                raise HTTPException(
                    422,
                    {
                        "code": "validation_failed",
                        "message": str(exc),
                        "validation": exc.validation.model_dump(),
                    },
                ) from exc
            except ValueError as exc:
                raise HTTPException(400, {"code": "invalid_state", "message": str(exc)}) from exc
            except CaseVersionConflictError as exc:
                raise HTTPException(409, {"code": exc.code, "message": str(exc)}) from exc
        return {
            "case": state.model_dump(),
            "sent_turn": state.history[-1].model_dump(),
            "via": "manual",
        }

    return router
