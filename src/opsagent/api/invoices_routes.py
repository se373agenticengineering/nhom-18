"""API đối chiếu hoá đơn 3 bên cho màn hình Web `/invoices` (UC-04, fix_be.md §2.1)."""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.core.schemas import Identity
from opsagent.finance.workflow import FinanceWorkflow
from opsagent.gateway.telegram import TelegramGateway
from opsagent.policy import hooks
from opsagent.policy.messages import denial_message

ROOT = Path(__file__).resolve().parents[3]
MAX_INVOICE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = frozenset({".pdf", ".png", ".jpg", ".jpeg"})

_FALLBACK_HTML = (
    "<!doctype html><html lang='vi'><head><meta charset='utf-8'><title>Đối chiếu hoá đơn 3 bên</title></head>"
    "<body><h1>Đối chiếu hoá đơn 3 bên (UC-04)</h1>"
    "<p>Giao diện tĩnh đang chờ bổ sung tại web/invoices.html; API POST /api/invoices/reconcile đã sẵn sàng.</p>"
    "</body></html>"
)


def _safe_sample_path(samples_dir: Path, sample_name: str) -> Path:
    """Chống path traversal: chỉ nhận đúng basename tồn tại trong `data/invoices/` với đuôi hợp lệ."""
    raw = str(sample_name or "").strip()
    if not raw or "/" in raw or "\\" in raw or raw in {".", ".."} or Path(raw).name != raw:
        raise HTTPException(422, "Tên hoá đơn mẫu không hợp lệ.")
    if Path(raw).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(422, "Định dạng hoá đơn mẫu không được hỗ trợ.")
    base = samples_dir.resolve()
    target = (base / raw).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(404, "Không tìm thấy hoá đơn mẫu.")
    return target


def invoices_router(
    session_dep: Callable[..., dict[str, Any]],
    *,
    db_dir: Path | str | None = None,
    samples_dir: Path | str | None = None,
    workflow_dir: Path | str | None = None,
    web_dir: Path | str | None = None,
    llm: Any = None,
) -> APIRouter:
    router = APIRouter()
    resolved_samples = Path(samples_dir or ROOT / "data" / "invoices")
    resolved_web = Path(web_dir or ROOT / "web")

    def _resolve_db_dir() -> Path:
        return Path(db_dir or os.getenv("DB_DIR", ROOT / "var"))

    def _resolve_workflow_dir() -> Path:
        return Path(workflow_dir or (_resolve_db_dir() / "uc04"))

    @router.get("/invoices", response_class=HTMLResponse)
    def invoices_page() -> str:
        page = resolved_web / "invoices.html"
        return page.read_text(encoding="utf-8") if page.is_file() else _FALLBACK_HTML

    @router.get("/api/invoices/samples")
    def list_invoice_samples(request: Request) -> dict[str, Any]:
        current = session_dep(request)
        ident = Identity(**current["identity"])
        run_id = f"run_inv_samples_{uuid.uuid4().hex[:8]}"
        verdict = hooks.check_resource(ident, "finance.invoice", "read", run_id=run_id, tool="api:invoices_samples")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "finance.invoice"))
        items: list[dict[str, Any]] = []
        if resolved_samples.is_dir():
            for path in sorted(resolved_samples.iterdir()):
                if path.is_file() and path.suffix.lower() in ALLOWED_EXTENSIONS:
                    size = path.stat().st_size
                    items.append({"name": path.name, "size": size, "size_bytes": size})
        return {"samples": items}

    @router.post("/api/invoices/reconcile")
    async def reconcile_invoice_endpoint(
        request: Request,
        file: Annotated[UploadFile | None, File()] = None,
        sample_name: Annotated[str | None, Form()] = None,
        po_no: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        current = session_dep(request)
        ident = Identity(**current["identity"])
        run_id = f"run_inv_{uuid.uuid4().hex[:10]}"
        verdict = hooks.check_resource(ident, "finance.invoice", "read", run_id=run_id, tool="api:invoices_reconcile")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "finance.invoice"))

        clean_sample = (sample_name or "").strip() or None
        clean_po = (po_no or "").strip() or None
        if file is None and not clean_sample:
            raise HTTPException(422, "Cần tải lên tệp hoá đơn (PDF/PNG/JPG) hoặc chọn hoá đơn mẫu.")
        if file is not None and clean_sample:
            raise HTTPException(422, "Chỉ chọn tệp tải lên hoặc hoá đơn mẫu, không gửi đồng thời cả hai.")

        target_db_dir = _resolve_db_dir()
        ledger_db = target_db_dir / "ledger.db"
        approvals_db = target_db_dir / "approvals.db"
        if not ledger_db.is_file() or not approvals_db.is_file():
            raise HTTPException(503, "Chưa có dữ liệu sổ cái/phê duyệt (chạy scripts/seed.py trước).")

        with tempfile.TemporaryDirectory(prefix="gomoc-inv-upload-") as tmp:
            if clean_sample is not None:
                invoice_path = _safe_sample_path(resolved_samples, clean_sample)
            else:
                assert file is not None
                orig_name = Path(file.filename or "").name
                ext = Path(orig_name).suffix.lower()
                if ext not in ALLOWED_EXTENSIONS:
                    raise HTTPException(422, "Chỉ hỗ trợ định dạng .pdf, .png, .jpg hoặc .jpeg.")
                raw_bytes = await file.read(MAX_INVOICE_BYTES + 1)
                if not raw_bytes:
                    raise HTTPException(422, "Tệp hoá đơn rỗng.")
                if len(raw_bytes) > MAX_INVOICE_BYTES:
                    raise HTTPException(413, "Tệp hoá đơn vượt quá giới hạn 10 MB.")
                invoice_path = Path(tmp) / f"upload{ext}"
                invoice_path.write_bytes(raw_bytes)

            wf = FinanceWorkflow(
                _resolve_workflow_dir(),
                ledger_db=ledger_db,
                approvals_db=approvals_db,
                llm=llm,
            )
            try:
                proc_yaml = ROOT / "data" / "company" / "procurement.yaml"
                if clean_sample is not None and proc_yaml.is_file():
                    wf.repository.sync_procurement_yaml(proc_yaml)
                res = wf.run(ident, invoice_path, po_no=clean_po, run_id=run_id)
                snap = wf.graph.get_state(wf._config(run_id))
                state_vals = snap.values or {}
            finally:
                wf.close()

        invoice_data = state_vals.get("invoice")
        reconciliation = res.get("reconciliation") or state_vals.get("reconciliation")
        draft_entry = (reconciliation or {}).get("proposed_entries") or []
        security_flag = res.get("security_flag")
        bank_alert = (
            {
                "security_flag": security_flag,
                "approval_id": res.get("approval_id"),
                "approver_user_id": res.get("approver_user_id"),
                "approver_role": res.get("approver_role"),
                "reason": res.get("reason") or "",
            }
            if security_flag
            else None
        )
        payment_approval = None
        payment_request = res.get("payment_request")
        approval_id = res.get("approval_id")
        if not approval_id and (opened := (reconciliation or {}).get("open_payment")):
            # Hoá đơn đã có đề nghị đang mở: trả lại phiếu cũ để người dùng theo dõi, không tạo phiếu mới.
            approval_id = opened["approval_id"]
            payment_request = {"request_id": opened.get("request_id"), "deduplicated": True}
        if approval_id and not security_flag:
            approval_forbidden = False
            try:
                approval = ApprovalService(approvals_db=approvals_db).get_approval(ident, approval_id)
            except ApprovalServiceError as exc:
                approval = {}
                approval_forbidden = exc.status_code == 403
            if approval_forbidden:
                payment_approval = {
                    "approval_id": approval_id,
                    "approver_user_id": None,
                    "approver_role": None,
                    "status": None,
                    "view_restricted": True,
                    "payment_request": payment_request,
                }
            else:
                approver_uid = approval.get("approver_user_id")
                payload = approval.get("payload") if isinstance(approval.get("payload"), dict) else {}
                approver_role = approval.get("approver_role") or payload.get("approver_role")
                if approver_uid and not approver_role:
                    employee = TelegramGateway(db_path=_resolve_db_dir() / "hr.db").get_employee(approver_uid) or {}
                    approver_role = employee.get("role")
                    if approver_role == "manager" and employee.get("department") == "finance":
                        approver_role = "accountant_lead"
                payment_approval = {
                    "approval_id": approval_id,
                    "approver_user_id": approver_uid,
                    "approver_role": approver_role,
                    "status": approval.get("status"),
                    "view_restricted": False,
                    "payment_request": payment_request,
                }
        return {
            "run_id": run_id,
            "status": res.get("status", "done"),
            "invoice": invoice_data,
            "reconciliation": reconciliation,
            "draft_entry": draft_entry,
            "bank_alert": bank_alert,
            "payment_approval": payment_approval,
            "security_flag": security_flag,
            "reason": res.get("reason") or "",
            "approval_id": res.get("approval_id"),
            "approver_user_id": payment_approval["approver_user_id"]
            if payment_approval
            else res.get("approver_user_id"),
            "approver_role": payment_approval["approver_role"] if payment_approval else res.get("approver_role"),
            "raw_text": (invoice_data or {}).get("raw_text"),
            "error": res.get("error"),
        }

    return router
