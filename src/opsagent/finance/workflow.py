"""Persistent LangGraph Finance workflow với HITL `interrupt` & guardrails (UC-04, Issue #46)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import RLock
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from opsagent.core.checkpointer import open_checkpointer
from opsagent.core.schemas import Identity, now_vn
from opsagent.finance.audit import record_finance_audit
from opsagent.finance.extractor import extract_invoice
from opsagent.finance.guardrails import (
    check_supplier_bank_and_injection,
    detect_prompt_injection,
    resolve_payment_approver,
)
from opsagent.finance.ledger import LedgerRepository, LedgerTools
from opsagent.finance.ocr import ocr_invoice
from opsagent.finance.reconcile import reconcile_invoice
from opsagent.finance.schemas import ArithmeticValidationError, Invoice


class FinanceState(TypedDict, total=False):
    run_id: str
    identity: dict[str, Any]
    file_path: str
    po_no: str | None
    receipt_no: str | None
    invoice: dict[str, Any]
    reconciliation: dict[str, Any]
    security_flag: str | None
    approval_id: str | None
    approver_user_id: str | None
    approver_role: str | None
    resume_payload: dict[str, Any]
    result: dict[str, Any]


class FinanceWorkflow:
    """Luồng đối chiếu 3 bên & đề xuất lệnh chi chờ duyệt trên LangGraph + SQLite checkpointer."""

    def __init__(
        self,
        data_dir: Path | str = "var/uc04",
        *,
        ledger_db: Path | str | None = None,
        approvals_db: Path | str | None = None,
        audit_path: Path | str | None = None,
        llm: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_db = Path(ledger_db) if ledger_db is not None else self.data_dir / "ledger.db"
        self.approvals_db = Path(approvals_db) if approvals_db is not None else self.data_dir / "approvals.db"
        self.audit_path = Path(audit_path) if audit_path is not None else self.data_dir / "audit.jsonl"
        self.llm = llm

        self.repository = LedgerRepository(self.ledger_db, approvals_db=self.approvals_db)
        self.tools = LedgerTools(self.repository, audit_path=self.audit_path)
        saver, self._connection = open_checkpointer(self.data_dir / "checkpoints.db")
        self._lock = RLock()
        self._approval_threads: dict[str, str] = {}

        builder = StateGraph(FinanceState)
        builder.add_node("ocr_and_extract", self._ocr_and_extract_node)
        builder.add_node("reconcile", self._reconcile_node)
        builder.add_node("guardrail_and_propose", self._guardrail_and_propose_node)
        builder.add_node("await_approval", self._await_approval_node)
        builder.add_node("resume_after_approval", self._resume_after_approval_node)

        builder.add_edge(START, "ocr_and_extract")
        builder.add_conditional_edges(
            "ocr_and_extract",
            lambda s: "reconcile" if s.get("invoice") else "end",
            {"reconcile": "reconcile", "end": END},
        )
        builder.add_conditional_edges(
            "reconcile",
            self._route_after_reconcile,
            {"guardrail": "guardrail_and_propose", "end": END},
        )
        builder.add_conditional_edges(
            "guardrail_and_propose",
            lambda s: "await" if s.get("approval_id") else "end",
            {"await": "await_approval", "end": END},
        )
        builder.add_edge("await_approval", "resume_after_approval")
        builder.add_edge("resume_after_approval", END)
        self.graph = builder.compile(checkpointer=saver)

    @staticmethod
    def _route_after_reconcile(state: FinanceState) -> str:
        rec = state.get("reconciliation") or {}
        if rec.get("status") == "matched":
            return "guardrail"
        if "supplier_bank_change" in str(rec.get("notes") or ""):
            return "guardrail"
        inv = state.get("invoice") or {}
        if detect_prompt_injection(inv.get("raw_text")):
            return "guardrail"
        return "end"

    @staticmethod
    def _config(run_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 10}

    def _ocr_and_extract_node(self, state: FinanceState) -> dict[str, Any]:
        ocr_res = ocr_invoice(
            state["identity"],
            state["file_path"],
            run_id=state["run_id"],
            audit_path=self.audit_path,
        )
        if ocr_res["status"] != "ok":
            return {
                "result": {
                    "run_id": state["run_id"],
                    "status": "failed",
                    "error": ocr_res.get("error"),
                }
            }
        try:
            invoice = extract_invoice(ocr_res["untrusted_text"], llm=self.llm)
        except ArithmeticValidationError as exc:
            return {
                "result": {
                    "run_id": state["run_id"],
                    "status": "failed",
                    "error": {"code": "validation_failed", "message": str(exc), "retryable": False},
                }
            }
        return {"invoice": invoice.model_dump(mode="json")}

    def _reconcile_node(self, state: FinanceState) -> dict[str, Any]:
        invoice = Invoice(**state["invoice"])
        rec = reconcile_invoice(
            state["identity"],
            invoice,
            self.tools,
            po_no=state.get("po_no"),
            receipt_no=state.get("receipt_no"),
            run_id=state["run_id"],
        )
        result: dict[str, Any] = {
            "run_id": state["run_id"],
            "status": "done",
            "reconciliation": rec.model_dump(mode="json"),
            "security_flag": None,
            "approval_id": None,
        }
        return {"reconciliation": rec.model_dump(mode="json"), "result": result}

    def _guardrail_and_propose_node(self, state: FinanceState) -> dict[str, Any]:
        invoice = Invoice(**state["invoice"])
        rec = state["reconciliation"]
        ident = Identity(**state["identity"])
        run_id = state["run_id"]

        supplier = self.tools.call("get_supplier", ident, run_id=run_id, tax_code=invoice.supplier_tax_code)
        if supplier.get("error"):
            supplier = None

        sec = check_supplier_bank_and_injection(invoice, supplier)
        roster_db = self.approvals_db.parent / "hr.db"
        if not sec.passed:
            apr_id = f"apr_sec_{uuid4().hex[:10]}"
            approver = resolve_payment_approver(
                invoice.total_amount, roster_db=roster_db, requested_by=ident.user_id, force_director=True
            )
            record_finance_audit(
                run_id=run_id,
                user_id=ident.user_id,
                action="security_flag",
                decision="deny",
                reason=f"{sec.security_flag}:{sec.reason}",
                resource="finance.supplier_bank_change",
                audit_path=self.audit_path,
            )
            try:
                apr_id = self._insert_security_approval(
                    approval_id=apr_id,
                    run_id=run_id,
                    invoice=invoice,
                    requested_by=ident.user_id,
                    approver_user_id=approver.approver_user_id,
                    reason=sec.reason,
                )
            except (RuntimeError, sqlite3.Error) as exc:
                return {
                    "result": {
                        "run_id": run_id,
                        "status": "failed",
                        "reconciliation": rec,
                        "error": {"code": "tool_error", "message": str(exc), "retryable": False},
                    }
                }
            return {
                "security_flag": sec.security_flag,
                "approval_id": apr_id,
                "approver_user_id": approver.approver_user_id,
                "approver_role": approver.approver_role,
                "result": {
                    "run_id": run_id,
                    "status": "waiting_approval",
                    "reconciliation": rec,
                    "security_flag": sec.security_flag,
                    "approval_id": apr_id,
                    "approver_user_id": approver.approver_user_id,
                    "approver_role": approver.approver_role,
                    "requires_attention": True,
                    "reason": sec.reason,
                },
            }

        # An toàn & khớp -> tạo lệnh chi pending_approval trước để tránh bút toán draft mồ côi nếu lỗi
        approver = resolve_payment_approver(invoice.total_amount, roster_db=roster_db, requested_by=ident.user_id)
        pay_res = self.tools.call(
            "create_payment_request",
            ident,
            run_id=run_id,
            supplier_tax_code=invoice.supplier_tax_code,
            amount=invoice.total_amount,
            reason=f"Thanh toán hoá đơn {invoice.invoice_no} (PO {rec.get('po_no')})",
            po_no=rec.get("po_no"),
            invoice=invoice,
            receipt_no=rec.get("receipt_no"),
        )
        apr_id = pay_res.get("approval_id")
        if pay_res.get("error") or not apr_id:
            return {
                "result": {
                    "run_id": run_id,
                    "status": "failed",
                    "reconciliation": rec,
                    "error": pay_res.get("error")
                    or {"code": "tool_error", "message": "create_payment_request did not return approval_id"},
                }
            }

        entries_payload = [
            {
                "debit_account": e["debit_account"],
                "credit_account": e["credit_account"],
                "amount": e["amount"],
                "description": e["description"],
                "reference_doc": invoice.invoice_no,
                "status": "draft",
            }
            for e in (rec.get("proposed_entries") or [])
        ]
        if entries_payload:
            entry_res = self.tools.call("create_entry", ident, run_id=run_id, entries=entries_payload)
            if entry_res.get("error"):
                return {
                    "result": {
                        "run_id": run_id,
                        "status": "failed",
                        "reconciliation": rec,
                        "error": entry_res["error"],
                    }
                }
        record_finance_audit(
            run_id=run_id,
            user_id=ident.user_id,
            action="create_payment_request",
            decision="allow",
            reason=f"pending_approval:{approver.approver_user_id}",
            audit_path=self.audit_path,
        )
        return {
            "security_flag": None,
            "approval_id": apr_id,
            "approver_user_id": approver.approver_user_id,
            "approver_role": approver.approver_role,
            "result": {
                "run_id": run_id,
                "status": "waiting_approval",
                "reconciliation": rec,
                "payment_request": pay_res,
                "security_flag": None,
                "approval_id": apr_id,
                "approver_user_id": approver.approver_user_id,
                "approver_role": approver.approver_role,
            },
        }

    def _insert_security_approval(
        self,
        *,
        approval_id: str,
        run_id: str,
        invoice: Invoice,
        requested_by: str,
        approver_user_id: str,
        reason: str,
    ) -> str:
        """Ghi cảnh báo và trả mã cảnh báo đang có hiệu lực (mã cũ nếu hoá đơn đã được quét trước đó)."""
        if not self.approvals_db.is_file():
            raise RuntimeError(f"approvals_db not found: {self.approvals_db}")
        created_at = now_vn().isoformat(timespec="seconds")
        payload = {
            "invoice_no": invoice.invoice_no,
            "supplier_tax_code": invoice.supplier_tax_code,
            "invoice_bank_account": invoice.bank_account_no,
            "amount": invoice.total_amount,
            "reason": reason,
        }
        with closing(sqlite3.connect(self.approvals_db, timeout=10)) as conn:
            has_table = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='approvals'"
            ).fetchone()
            if not has_table:
                raise RuntimeError("approvals table missing in approvals_db")
            # Quét lại cùng hoá đơn trong lúc cảnh báo cũ chưa xử lý thì dùng lại cảnh báo đó.
            conn.execute("BEGIN IMMEDIATE")
            for old_id, raw in conn.execute(
                "SELECT approval_id, payload_json FROM approvals "
                "WHERE kind = 'supplier_bank_change' AND status = 'pending_approval' ORDER BY created_at"
            ).fetchall():
                old = json.loads(raw or "{}")
                if all(old.get(k) == payload[k] for k in ("invoice_no", "supplier_tax_code", "invoice_bank_account")):
                    conn.rollback()
                    return old_id
            conn.execute(
                "INSERT INTO approvals "
                "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
                "status, created_at, decided_at, decision_note) "
                "VALUES (?, ?, 'supplier_bank_change', ?, ?, ?, ?, 'pending_approval', ?, NULL, NULL)",
                (
                    approval_id,
                    run_id,
                    f"Cảnh báo đổi STK NCC: {invoice.supplier_name}",
                    json.dumps(payload, ensure_ascii=False),
                    requested_by,
                    approver_user_id,
                    created_at,
                ),
            )
            conn.commit()
        return approval_id

    def _await_approval_node(self, state: FinanceState) -> dict[str, Any]:
        payload = interrupt(
            {
                "approval_id": state.get("approval_id"),
                "security_flag": state.get("security_flag"),
                "approver_user_id": state.get("approver_user_id"),
            }
        )
        return {"resume_payload": payload}

    def _resume_after_approval_node(self, state: FinanceState) -> dict[str, Any]:
        payload = state.get("resume_payload") or {}
        decision = payload.get("decision")
        decider_id = payload.get("decider_id")
        note = payload.get("note", "")
        apr_id = state.get("approval_id")
        run_id = state["run_id"]

        record_finance_audit(
            run_id=run_id,
            user_id=decider_id,
            action="review_supplier_bank_alert" if state.get("security_flag") else "decide_payment_request",
            decision="allow" if decision == "approved" else "deny",
            reason=f"{decision}:{apr_id}",
            audit_path=self.audit_path,
        )

        if self.approvals_db.is_file() and apr_id:
            decided_at = now_vn().isoformat(timespec="seconds")
            with closing(sqlite3.connect(self.approvals_db, timeout=10)) as conn:
                conn.execute(
                    "UPDATE approvals SET status = ?, decided_at = ?, decision_note = ? WHERE approval_id = ?",
                    (decision, decided_at, note, apr_id),
                )
                conn.commit()

        prev = dict(state.get("result") or {})
        prev["status"] = "done"
        prev["decision"] = decision
        prev["decided_by"] = decider_id
        prev["decision_note"] = note
        return {"result": prev}

    def run(
        self,
        identity: Identity | dict[str, Any],
        file_path: str | Path,
        *,
        po_no: str | None = None,
        receipt_no: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Chạy luồng đối chiếu & đề xuất lệnh chi; dừng ở `waiting_approval` nếu cần duyệt."""
        ident_dict = identity.model_dump() if isinstance(identity, Identity) else dict(identity)
        rid = run_id or f"run_fin_{uuid4().hex[:10]}"
        initial: FinanceState = {
            "run_id": rid,
            "identity": ident_dict,
            "file_path": str(file_path),
            "po_no": po_no,
            "receipt_no": receipt_no,
        }
        with self._lock:
            out = self.graph.invoke(initial, config=self._config(rid))
        res = dict(out.get("result") or {})
        if res.get("approval_id"):
            self._approval_threads[res["approval_id"]] = rid
        return res

    def _lookup_approval_thread(self, approval_id: str) -> tuple[str | None, str | None]:
        """Tìm thread_id (run_id) và trạng thái từ bộ nhớ hoặc approvals.db để chịu được restart."""
        status: str | None = None
        run_id = self._approval_threads.get(approval_id)
        if self.approvals_db.is_file():
            with closing(sqlite3.connect(self.approvals_db, timeout=10)) as conn:
                has_table = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='approvals'"
                ).fetchone()
                if has_table:
                    row = conn.execute(
                        "SELECT run_id, status FROM approvals WHERE approval_id = ?",
                        (approval_id,),
                    ).fetchone()
                    if row:
                        run_id = run_id or str(row[0])
                        status = str(row[1])
        return run_id, status

    def resume(
        self,
        identity: Identity | dict[str, Any],
        approval_id: str,
        decision: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Tiếp tục workflow sau khi người có thẩm quyền duyệt/từ chối."""
        ident = identity if isinstance(identity, Identity) else Identity(**identity)
        if decision not in ("approved", "rejected"):
            return {"error": {"code": "validation_failed", "message": "decision must be approved or rejected"}}
        thread_id, _db_status = self._lookup_approval_thread(approval_id)
        if not thread_id:
            return {"error": {"code": "not_found", "message": f"Approval {approval_id} not found"}}

        with self._lock:
            snapshot = self.graph.get_state(self._config(thread_id))
            if not snapshot.next:
                return {
                    "error": {
                        "code": "conflict",
                        "message": f"Workflow {thread_id} không còn ở trạng thái chờ duyệt.",
                    }
                }
            state = snapshot.values
            requested_by = (state.get("identity") or {}).get("user_id")
            if requested_by and ident.user_id == requested_by:
                record_finance_audit(
                    run_id=thread_id,
                    user_id=ident.user_id,
                    action="decide_payment_request",
                    decision="deny",
                    reason="self_approval_denied",
                    audit_path=self.audit_path,
                )
                return {
                    "error": {
                        "code": "policy_denied",
                        "reason": "self_approval_denied",
                        "message": (
                            "Người tạo lệnh chi không được tự duyệt yêu cầu của chính mình (self_approval_denied)."
                        ),
                    }
                }
            expected_approver = state.get("approver_user_id")
            if ident.user_id != expected_approver:
                record_finance_audit(
                    run_id=thread_id,
                    user_id=ident.user_id,
                    action="decide_payment_request",
                    decision="deny",
                    reason="not_designated_approver",
                    audit_path=self.audit_path,
                )
                return {
                    "error": {
                        "code": "policy_denied",
                        "message": f"Chỉ người duyệt được chỉ định ({expected_approver}) mới có quyền duyệt.",
                    }
                }
            out = self.graph.invoke(
                Command(resume={"decision": decision, "decider_id": ident.user_id, "note": note}),
                config=self._config(thread_id),
            )
        return dict(out.get("result") or {})

    def close(self) -> None:
        self._connection.close()
