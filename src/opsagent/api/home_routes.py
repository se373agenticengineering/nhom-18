"""Số liệu "Cần chú ý" cho trang chủ: công nợ đến hạn và chuyến hàng, lọc theo quyền của người xem."""

import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends

from opsagent.core.schemas import Identity
from opsagent.graph.classify import current_time
from opsagent.policy import audit, hooks
from opsagent.scheduler.metrics import SqliteSources
from opsagent.stock_transfers import StockTransfers, TransferError


def home_router(session: Callable, data_dir: Path) -> APIRouter:
    router = APIRouter(prefix="/api/home")

    @router.get("/brief")
    def brief(current: Annotated[dict, Depends(session)]) -> dict[str, Any]:
        """Nhóm người xem không có quyền trả `None` để giao diện bỏ qua, không báo số 0 sai."""
        viewer, now = Identity(**current["identity"]), current_time()
        run_id = f"home_{uuid.uuid4().hex[:8]}"
        payables = transfers = None
        with audit.via_context("manual"):
            allowed = hooks.check_resource(
                viewer, "finance.ledger", "read", run_id=run_id, tool="api:home_brief"
            ).allowed
        if allowed:
            section = SqliteSources(data_dir).collect("payables_due", viewer, now, "week")
            if section.status == "ok":
                invoices = section.data.get("invoices") or []
                due = sorted(str(i["due_date"]) for i in invoices if i.get("due_date"))
                payables = {
                    "count": len(invoices),
                    "total": int(section.data.get("total_amount") or 0),
                    "next": due[0] if due else None,
                }
        try:
            trips = StockTransfers(data_dir).list(viewer)
        except TransferError:
            trips = None
        if trips is not None:
            since = (now - timedelta(days=30)).date().isoformat()
            transfers = {
                "open": sum(t["status"] not in {"received", "rejected", "cancelled"} for t in trips),
                "explain": sum(bool(t["needs_explanation"]) for t in trips),
                "short": sum(
                    t["status"] == "received"
                    and t["received_quantity"] is not None
                    and t["received_quantity"] < t["quantity"]
                    and str(t["received_at"] or "")[:10] >= since
                    for t in trips
                ),
            }
        return {"payables": payables, "transfers": transfers}

    return router
