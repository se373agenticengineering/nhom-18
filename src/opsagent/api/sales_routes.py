"""Biểu mẫu UC-05 dùng danh tính và CSRF của Workspace."""

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from opsagent.core.schemas import Identity
from opsagent.mcp.sales_mcp import verify_sales
from opsagent.policy import audit, hooks
from opsagent.policy.engine import get_engine
from opsagent.sales import board
from opsagent.sales.crm import CustomerForm, SalesError
from opsagent.sales.quote import QuoteForm, catalog
from opsagent.sales.service import SalesService, sales_run_id


class DealForm(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    stage: str
    note: str = Field(min_length=1, max_length=2000)
    value: int | None = Field(default=None, ge=0, le=10_000_000_000)


def sales_router(session, db_dir, trace_root=None):
    router = APIRouter(prefix="/api/sales/uc05")
    service = SalesService(db_dir, trace_root)
    files = Path(db_dir) / "quotes"

    def caller(current: Annotated[dict, Depends(session)]):
        try:
            return verify_sales(current["identity"])
        except SalesError as exc:
            raise HTTPException(403, str(exc)) from exc

    def respond(run_id, call):
        try:
            with audit.via_context("manual"):
                result = call()
        except SalesError as exc:
            raise HTTPException(422, str(exc)) from exc
        if "error" in result:
            error = result["error"]
            status = {"policy_denied": 403, "not_found": 404, "tool_timeout": 503, "tool_error": 503}
            raise HTTPException(status.get(error["code"], 422), error["message"])
        return result | {"run_id": run_id}

    @router.get("/customers")
    def search(query: str, identity: Annotated[Identity, Depends(caller)]):
        run = sales_run_id()
        return respond(run, lambda: service.call("crm_mcp", "search_customer", identity, run, query=query))

    @router.post("/customers")
    def new_customer(payload: CustomerForm, identity: Annotated[Identity, Depends(caller)]):
        run = sales_run_id()
        return respond(
            run, lambda: service.call("crm_mcp", "create_customer", identity, run, form=payload.model_dump())
        )

    @router.post("/deal")
    def deal(payload: DealForm, identity: Annotated[Identity, Depends(caller)]):
        run = sales_run_id()
        return respond(run, lambda: service.call("crm_mcp", "update_deal", identity, run, **payload.model_dump()))

    @router.post("/preview")
    def preview(payload: QuoteForm, identity: Annotated[Identity, Depends(caller)]):
        run = sales_run_id()
        return respond(run, lambda: service.preview(identity, run, payload))

    @router.post("/quotes")
    def quote(payload: QuoteForm, identity: Annotated[Identity, Depends(caller)]):
        run = sales_run_id()
        return respond(run, lambda: service.issue(identity, run, payload))

    def view(identity, resource, run_id, call):
        """Đọc dữ liệu trang CRM: kiểm policy trước, rồi trả lỗi theo cùng quy ước với các route ghi."""
        verdict = hooks.check_resource(identity, resource, "read", run_id=run_id, tool="api:sales_board")
        if not verdict.allowed:
            raise HTTPException(403, "Bạn không có quyền xem dữ liệu này.")
        try:
            return call()
        except SalesError as exc:
            status = {"not_found": 404, "tool_error": 503}.get(exc.code, 422)
            raise HTTPException(status, str(exc)) from exc

    @router.get("/board/customers")
    def customer_list(
        identity: Annotated[Identity, Depends(caller)],
        query: Annotated[str, Query(max_length=120)] = "",
        tier: str = "",
        stage: str = "",
        page: Annotated[int, Query(ge=1)] = 1,
    ):
        return view(
            identity,
            "sales.crm",
            sales_run_id(),
            lambda: board.list_customers(db_dir, query=query, tier=tier, stage=stage, page=page),
        )

    @router.get("/board/customers/{customer_id}")
    def customer_profile(customer_id: str, identity: Annotated[Identity, Depends(caller)]):
        inbox = get_engine().check(identity, "cs.inbox", "read").allowed
        return view(
            identity,
            "sales.crm",
            sales_run_id(),
            lambda: board.profile(db_dir, identity, customer_id, can_read_inbox=inbox),
        )

    @router.get("/board/deals")
    def deals(identity: Annotated[Identity, Depends(caller)]):
        return view(identity, "sales.crm", sales_run_id(), lambda: board.deal_board(db_dir))

    @router.get("/board/quotes")
    def quote_list(identity: Annotated[Identity, Depends(caller)]):
        return view(identity, "sales.quote", sales_run_id(), lambda: board.list_quotes(db_dir, identity))

    @router.get("/catalog")
    def price_list(identity: Annotated[Identity, Depends(caller)]):
        policy = catalog()
        keep = {k: policy[k] for k in ("discounts", "sales_limit", "maximum_discount")}
        items = [{"sku": sku} | item for sku, item in policy["prices"].items()]
        return view(identity, "sales.quote", sales_run_id(), lambda: keep | {"items": items})

    @router.get("/quotes/{quote_id}")
    def download(quote_id: str, identity: Annotated[Identity, Depends(caller)], draft: bool = False):
        if not re.fullmatch(r"quote_[0-9a-f]{32}", quote_id):
            raise HTTPException(404, "Không tìm thấy báo giá.")
        owner = files / (quote_id + ".owner")
        target = files / (quote_id + (".eml" if draft else ".docx"))
        if (
            not owner.is_file()
            or not target.is_file()
            or (owner.read_text(encoding="utf-8") != identity.user_id and identity.role != "director")
        ):
            raise HTTPException(404, "Không tìm thấy báo giá.")
        return FileResponse(
            target,
            filename=target.name,
            media_type=(
                "message/rfc822" if draft else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
        )

    return router
