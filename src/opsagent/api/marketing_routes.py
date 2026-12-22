"""Điểm vào Web và Orchestrator của lịch nội dung Marketing (UC-10)."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

from opsagent.core.schemas import ErrorInfo, Identity, Subtask, SubtaskResult
from opsagent.graph.dispatch import current_run_id
from opsagent.marketing.calendar import GoogleCalendar
from opsagent.marketing.evaluator import generate_reviewed_content_plan
from opsagent.marketing.plans import MarketingPlanError, MarketingPlans
from opsagent.marketing.schemas import ContentPlanRequest
from opsagent.policy import hooks


def _check(identity: Identity, action: str, run_id: str) -> None:
    verdict = hooks.check_resource(
        identity, "marketing.content_plan", action, run_id=run_id, tool="marketing.content_plan"
    )
    if not verdict.allowed:
        raise MarketingPlanError("Bạn không có quyền thao tác với lịch nội dung Marketing.", 403)


def _prepare(identity, request, *, plans, llm, retriever, run_id):
    _check(identity, "create", run_id)
    if llm is None or getattr(llm, "provider", "") == "demo":
        raise MarketingPlanError("Chưa bật mô hình để sinh và kiểm tra lịch Marketing.", 503)
    review = generate_reviewed_content_plan(identity, request, llm, retriever=retriever)
    if review.draft is None:
        message = "Chưa sinh được lịch Marketing. Hãy kiểm tra dữ liệu nguồn và thử lại."
        raise MarketingPlanError(message, 422 if review.error and review.error.code == "validation_failed" else 503)
    plan_id, review = plans.save(identity, review, run_id=run_id)
    return {"plan_id": plan_id, "review": review.model_dump(mode="json")}


def marketing_handler(db_dir: Path, llm, retriever=None):
    plans = MarketingPlans(db_dir / "approvals.db")

    def handle(subtask: Subtask, identity: Identity) -> SubtaskResult:
        try:
            values = subtask.inputs
            channels = values.get("channels")
            if isinstance(channels, str):
                channels = channels.split(",")
            if isinstance(channels, list):
                channels = [
                    channel.strip().lower() if isinstance(channel, str) else channel
                    for channel in channels
                    if not isinstance(channel, str) or channel.strip()
                ]
            request = ContentPlanRequest(
                month=values.get("month"),
                channels=channels,
                brief=values.get("brief") or "",
            )
            run_id = current_run_id() or f"mkt_{uuid4().hex}"
            result = _prepare(
                identity, request, plans=plans, llm=llm, retriever=retriever, run_id=f"{run_id}_{subtask.id}"
            )
        except (ValidationError, MarketingPlanError) as exc:
            summary = (
                str(exc)
                if isinstance(exc, MarketingPlanError)
                else "Cần tháng YYYY-MM và kênh Facebook hoặc Instagram."
            )
            code = "policy_denied" if isinstance(exc, MarketingPlanError) and exc.status == 403 else "validation_failed"
            if isinstance(exc, MarketingPlanError) and exc.status == 503:
                code = "tool_error"
            return SubtaskResult(
                subtask_id=subtask.id,
                department="marketing",
                status="failed",
                summary=summary,
                error=ErrorInfo(code=code, message=summary),
            )
        plan_id = result["plan_id"]
        ready = result["review"]["status"] == "ready_for_approval"
        summary = (
            "Đã soạn bản nháp lịch Marketing, chưa gửi duyệt. Bạn mở lịch và bấm Gửi trưởng phòng duyệt."
            if ready
            else "Bản nháp Marketing còn lỗi cần rà soát."
        )
        summary += f" Lịch có {len(result['review']['draft']['posts'])} bài."
        summary += "".join(f" {notice}" for notice in result["review"]["notices"])
        return SubtaskResult(
            subtask_id=subtask.id,
            department="marketing",
            status="done",
            summary=summary,
            output={
                "plan_id": plan_id,
                "url": f"/marketing?plan={plan_id}",
                "review_status": result["review"]["status"],
                "notices": result["review"]["notices"],
            },
        )

    return handle


def marketing_router(
    session: Callable[[Request], dict],
    *,
    db_dir: Path,
    llm=None,
    retriever=None,
    calendar: GoogleCalendar | None = None,
) -> APIRouter:
    router = APIRouter()
    plans = MarketingPlans(db_dir / "approvals.db")

    @router.get("/api/marketing/plans")
    def list_plans(current: Annotated[dict, Depends(session)], plan_id: str | None = None):
        ident = Identity(**current["identity"])
        try:
            _check(ident, "read", f"mkt_{uuid4().hex}")
            return {"items": plans.list(ident, plan_id)}
        except MarketingPlanError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.post("/api/marketing/plans")
    def create_plan(request: ContentPlanRequest, current: Annotated[dict, Depends(session)]):
        try:
            return _prepare(
                Identity(**current["identity"]),
                request,
                plans=plans,
                llm=llm,
                retriever=retriever,
                run_id=f"mkt_{uuid4().hex}",
            )
        except MarketingPlanError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.post("/api/marketing/plans/{plan_id}/submit")
    def submit_plan(plan_id: str, current: Annotated[dict, Depends(session)]):
        ident = Identity(**current["identity"])
        try:
            _check(ident, "request", f"mkt_{uuid4().hex}")
            return {"approval_id": plans.submit(ident, plan_id)}
        except MarketingPlanError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.post("/api/marketing/approvals/{approval_id}/sync")
    def retry_sync(approval_id: str, current: Annotated[dict, Depends(session)]):
        ident = Identity(**current["identity"])
        try:
            _check(ident, "approve", f"mkt_{uuid4().hex}")
            return plans.sync(ident, approval_id, calendar=calendar)
        except MarketingPlanError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    return router
