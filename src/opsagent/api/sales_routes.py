"""Biểu mẫu UC-05 dùng danh tính và CSRF của Workspace."""

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from opsagent.core.schemas import Identity
from opsagent.mcp.sales_mcp import verify_sales
from opsagent.sales.crm import CustomerForm, SalesError
from opsagent.sales.quote import QuoteForm, save_file
from opsagent.sales.service import SalesService, sales_run_id


class DealForm(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    stage: str
    note: str = Field(min_length=1, max_length=2000)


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
        output = respond(run, lambda: service.issue(identity, run, payload))
        if output.get("status") == "saved":
            save_file(db_dir, output["quote_id"] + ".owner", identity.user_id.encode())
        return output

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
