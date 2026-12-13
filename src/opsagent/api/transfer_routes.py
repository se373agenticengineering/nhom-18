"""Giao nhận bằng phiên đăng nhập, CSRF do gateway kiểm; không có tool cho agent ghi."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from opsagent.core.schemas import Identity
from opsagent.policy import audit
from opsagent.stock_transfers import StockTransfers, TransferError


class TransferStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["handover", "pickup", "deliver", "receive", "reset"]
    driver_user_id: str | None = None
    assignment_id: str | None = None
    quantity: Annotated[int, Field(strict=True, ge=0)] | None = None
    reason: str = Field(default="", max_length=1000)


def transfer_router(session, data_dir):
    router = APIRouter(prefix="/api/transfers")

    def service():
        return StockTransfers(data_dir)

    def execute(fn):
        try:
            with audit.via_context("manual"):
                return fn()
        except TransferError as exc:
            raise HTTPException({"policy_denied": 403, "not_found": 404}.get(exc.code, 409), str(exc)) from exc

    @router.get("")
    def list_transfers(current: Annotated[dict, Depends(session)]):
        return {"items": execute(lambda: service().list(Identity(**current["identity"])))}

    @router.get("/drivers")
    def drivers(current: Annotated[dict, Depends(session)]):
        return {"items": execute(lambda: service().drivers(Identity(**current["identity"])))}

    @router.post("/{request_id}/step")
    def step(request_id: str, body: TransferStep, current: Annotated[dict, Depends(session)]):
        return execute(lambda: service().transition(Identity(**current["identity"]), request_id, **body.model_dump()))

    return router
