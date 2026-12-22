"""ledger_mcp: MCP server cho dữ liệu Sổ cái & Mua hàng hư cấu (contracts §6, Issue #93).

Allowlist 6 tools:
- Đọc: `get_po`, `get_receipt`, `find_invoice`, `get_supplier`
- Ghi: `create_entry` (chỉ `draft`), `create_payment_request` (chỉ `pending_approval`)

Chạy stdio:
    python -m opsagent.mcp.ledger_mcp --data-dir var
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from opsagent.core.schemas import ErrorInfo, Identity, now_vn
from opsagent.core.trace import Tracer
from opsagent.finance.ledger import find_open_payment
from opsagent.policy import audit

from .client import MCPClient, stdio_params
from .server import build_server

SERVER = "ledger_mcp"
READ_TOOLS = frozenset({"get_po", "get_receipt", "find_invoice", "get_supplier"})
WRITE_TOOLS = frozenset({"create_entry", "create_payment_request"})
TOOLS = tuple(sorted(READ_TOOLS | WRITE_TOOLS))
OPS_TOOLS = frozenset({"get_supplier", "create_payment_request"})
PAYMENT_APPROVAL_THRESHOLD_VND = 20_000_000
PO_VAT_ALLOWANCE = 0.10  # VAT tối đa cộng thêm vào giá trị PO


class LedgerFailure(Exception):
    """Lỗi nghiệp vụ hoặc phân quyền chuẩn hoá của `ledger_mcp`."""

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_error_info(self) -> dict[str, Any]:
        return ErrorInfo(code=self.code, message=self.message, retryable=self.retryable).model_dump()


class LedgerTools:
    """Allowlisted Ledger tool handler với kiểm tra `Identity`/RBAC, timeout 10s và audit log."""

    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        ledger_db: Path | str | None = None,
        approvals_db: Path | str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
        audit_path: Path | str | None = None,
        trace: Tracer | None = None,
    ) -> None:
        if timeout <= 0 or not 0 <= max_retries <= 2:
            raise ValueError("Invalid timeout/retry policy")
        self.data_dir = Path(data_dir)
        self.ledger_db = Path(ledger_db) if ledger_db is not None else self.data_dir / "ledger.db"
        self.approvals_db = Path(approvals_db) if approvals_db is not None else self.data_dir / "approvals.db"
        self.timeout = timeout
        self.max_retries = max_retries
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.trace = trace

    def _connect(self, db_path: Path | None = None) -> sqlite3.Connection:
        target = db_path or self.ledger_db
        if not target.is_file():
            raise LedgerFailure("tool_error", f"Database not found: {target}")
        conn = sqlite3.connect(target, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _verify_identity(identity: dict[str, Any] | Identity | None, tool: str = "") -> Identity:
        try:
            ident = identity if isinstance(identity, Identity) else Identity(**(identity or {}))
        except Exception as exc:  # noqa: BLE001
            raise LedgerFailure("policy_denied", f"Invalid caller identity: {exc}") from exc
        # Khớp config/policy.yaml: quản lý/giám đốc ops được xem NCC và lập đề nghị thanh toán.
        ops_ok = ident.department == "ops" and ident.role in ("manager", "director") and tool in OPS_TOOLS
        if ident.department != "finance" and ident.role != "director" and not ops_ok:
            raise LedgerFailure(
                "policy_denied",
                f"Caller {ident.user_id} ({ident.department}/{ident.role}) may not access ledger_mcp",
            )
        return ident

    def _record_audit(
        self, run_id: str, user_id: str | None, tool: str, action: str, decision: str, reason: str
    ) -> None:
        if self.audit_path is None:
            return
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent="finance",
                tool=f"{SERVER}.{tool}",
                resource=f"ledger.{tool}",
                action=action,
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            pass

    @staticmethod
    def _parse_items(raw: str | None) -> list[dict[str, Any]]:
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []

    def _get_po(self, po_no: str) -> dict[str, Any]:
        code = str(po_no or "").strip()
        if not code:
            raise LedgerFailure("validation_failed", "po_no is required")
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM purchase_orders WHERE po_no = ?", (code,)).fetchone()
        if row is None:
            raise LedgerFailure("not_found", f"Purchase order {code} not found")
        res = dict(row)
        res["items"] = self._parse_items(res.get("items_json"))
        return res

    def _get_receipt(self, receipt_no: str | None = None, po_no: str | None = None) -> dict[str, Any]:
        rc_code = str(receipt_no or "").strip()
        po_code = str(po_no or "").strip()
        if not rc_code and not po_code:
            raise LedgerFailure("validation_failed", "receipt_no or po_no is required")
        with closing(self._connect()) as conn:
            if rc_code:
                row = conn.execute("SELECT * FROM receipts WHERE receipt_no = ?", (rc_code,)).fetchone()
                if row is None:
                    raise LedgerFailure("not_found", f"Receipt {rc_code} not found")
                if po_code and row["po_no"] != po_code:
                    raise LedgerFailure("validation_failed", f"Receipt {rc_code} does not belong to PO {po_code}")
                res = dict(row)
                res["items"] = self._parse_items(res.get("items_json"))
                return res
            rows = conn.execute(
                "SELECT * FROM receipts WHERE po_no = ? ORDER BY receipt_date, receipt_no",
                (po_code,),
            ).fetchall()
        if not rows:
            raise LedgerFailure("not_found", f"Receipt {po_code} not found")
        if len(rows) == 1:
            res = dict(rows[0])
            res["items"] = self._parse_items(res.get("items_json"))
            return res
        merged_by_sku: dict[str, dict[str, Any]] = {}
        receipt_nos: list[str] = []
        for r in rows:
            receipt_nos.append(str(r["receipt_no"]))
            for item in self._parse_items(r["items_json"]):
                sku = str(item.get("sku") or "")
                if sku in merged_by_sku:
                    merged_by_sku[sku]["qty"] = float(merged_by_sku[sku].get("qty", 0)) + float(item.get("qty", 0))
                else:
                    merged_by_sku[sku] = dict(item)
        res = dict(rows[-1])
        res["receipt_nos"] = receipt_nos
        res["items"] = list(merged_by_sku.values())
        return res

    def _find_invoice(self, supplier_tax_code: str, invoice_no: str) -> dict[str, Any]:
        tc = str(supplier_tax_code or "").strip()
        inv_no = str(invoice_no or "").strip()
        if not tc or not inv_no:
            raise LedgerFailure("validation_failed", "supplier_tax_code and invoice_no are required")
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM invoices WHERE supplier_tax_code = ? AND invoice_no = ?",
                (tc, inv_no),
            ).fetchone()
        if row is None:
            return {
                "found": False,
                "invoice": None,
                "open_payment": find_open_payment(self.approvals_db, tc, inv_no),
            }
        return {"found": True, "invoice": dict(row)}

    def _get_supplier(self, tax_code: str) -> dict[str, Any]:
        tc = str(tax_code or "").strip()
        if not tc:
            raise LedgerFailure("validation_failed", "tax_code is required")
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM suppliers WHERE tax_code = ?", (tc,)).fetchone()
        if row is None:
            raise LedgerFailure("not_found", f"Supplier {tc} not found")
        return dict(row)

    @staticmethod
    def _parse_positive_int(value: Any, field_name: str) -> int:
        if isinstance(value, bool):
            raise LedgerFailure("validation_failed", f"{field_name} must be a positive integer")
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise LedgerFailure("validation_failed", f"{field_name} must be an integer") from exc
        if parsed <= 0:
            raise LedgerFailure("validation_failed", f"{field_name} must be positive")
        return parsed

    def _create_entry(self, entries: list[dict[str, Any]], entry_date: str | None = None) -> dict[str, Any]:
        if not entries or not isinstance(entries, list):
            raise LedgerFailure("validation_failed", "entries must be a non-empty list")
        resolved_date = entry_date or now_vn().date().isoformat()
        created: list[dict[str, Any]] = []
        with closing(self._connect()) as conn:
            for item in entries:
                if not isinstance(item, dict):
                    raise LedgerFailure("validation_failed", "Each entry must be an object")
                if item.get("status") not in (None, "draft"):
                    raise LedgerFailure("policy_denied", "create_entry only allows status='draft'")
                amount = self._parse_positive_int(item.get("amount"), "amount")
                debit = str(item.get("debit_account") or item.get("account_debit") or "").strip()
                credit = str(item.get("credit_account") or item.get("account_credit") or "").strip()
                desc = str(item.get("description") or "").strip()
                if not debit or not credit or not desc:
                    raise LedgerFailure("validation_failed", "debit_account, credit_account, description are required")
                explicit_id = item.get("entry_id")
                entry_id = str(explicit_id or f"ent_{uuid.uuid4().hex[:12]}")
                ref_doc = str(item.get("reference_doc")).strip() if item.get("reference_doc") else None
                existing = None
                if explicit_id:
                    existing = conn.execute(
                        "SELECT entry_id, entry_date, account_debit, account_credit, amount, "
                        "description, reference_doc, status FROM entries WHERE entry_id = ?",
                        (entry_id,),
                    ).fetchone()
                elif ref_doc:
                    existing = conn.execute(
                        "SELECT entry_id, entry_date, account_debit, account_credit, amount, "
                        "description, reference_doc, status FROM entries "
                        "WHERE reference_doc = ? AND account_debit = ? AND account_credit = ? AND amount = ? LIMIT 1",
                        (ref_doc, debit, credit, amount),
                    ).fetchone()
                if existing is not None:
                    created.append(
                        {
                            "entry_id": existing["entry_id"],
                            "entry_date": existing["entry_date"],
                            "debit_account": existing["account_debit"],
                            "credit_account": existing["account_credit"],
                            "amount": existing["amount"],
                            "description": existing["description"],
                            "reference_doc": existing["reference_doc"],
                            "status": existing["status"],
                            "idempotent": True,
                        }
                    )
                    continue
                conn.execute(
                    "INSERT INTO entries "
                    "(entry_id, entry_date, account_debit, account_credit, amount, description, reference_doc, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'draft')",
                    (entry_id, resolved_date, debit, credit, amount, desc, ref_doc),
                )
                created.append(
                    {
                        "entry_id": entry_id,
                        "entry_date": resolved_date,
                        "debit_account": debit,
                        "credit_account": credit,
                        "amount": amount,
                        "description": desc,
                        "reference_doc": ref_doc,
                        "status": "draft",
                    }
                )
            conn.commit()
        return {"created": created, "count": len(created), "status": "draft"}

    def _check_po_for_payment(self, conn: sqlite3.Connection, po_no: str | None, tax_code: str, amount: int) -> None:
        """Đối chiếu PO trước khi lập đề nghị thanh toán (QT-FIN-02 §1.1, §1.2)."""
        if not po_no:
            raise LedgerFailure(
                "validation_failed", "Thiếu số PO: không lập đề nghị thanh toán khi chưa có đơn đặt hàng."
            )
        po = conn.execute(
            "SELECT supplier_tax_code, total_amount FROM purchase_orders WHERE po_no = ?", (po_no,)
        ).fetchone()
        if po is None:
            raise LedgerFailure("not_found", f"Không tìm thấy đơn đặt hàng {po_no}.")
        if po["supplier_tax_code"] != str(tax_code):
            raise LedgerFailure("validation_failed", f"PO {po_no} không thuộc nhà cung cấp {tax_code}.")
        if conn.execute("SELECT 1 FROM receipts WHERE po_no = ? LIMIT 1", (po_no,)).fetchone() is None:
            raise LedgerFailure("validation_failed", f"PO {po_no} chưa có phiếu nhập kho, chưa thể thanh toán.")
        limit = int(po["total_amount"] * (1 + PO_VAT_ALLOWANCE))
        committed = self._committed_amount(conn, po_no)
        if committed + amount > limit:
            raise LedgerFailure(
                "validation_failed",
                f"Tổng đề nghị cho PO {po_no} ({committed + amount:,} đồng) vượt giá trị PO kèm VAT ({limit:,} đồng).",
            )

    def _committed_amount(self, conn: sqlite3.Connection, po_no: str, exclude_request: str | None = None) -> int:
        """Tổng tiền các đề nghị đang chờ duyệt hoặc đã duyệt của một PO."""
        conn.execute("ATTACH DATABASE ? AS cap_db", (str(self.approvals_db),))
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(p.amount), 0) AS total FROM payment_requests p "
                "JOIN cap_db.approvals a ON a.approval_id = p.approval_id "
                "WHERE p.po_no = ? AND a.status IN ('pending', 'pending_approval', 'approved') "
                "AND p.request_id != ?",
                (po_no, exclude_request or ""),
            ).fetchone()
        finally:
            conn.execute("DETACH DATABASE cap_db")
        return int(row["total"])

    def _create_payment_request(
        self,
        identity: Identity,
        run_id: str,
        supplier_tax_code: str,
        amount: Any,
        reason: str,
        po_no: str | None = None,
    ) -> dict[str, Any]:
        clean_amount = self._parse_positive_int(amount, "amount")
        tc = str(supplier_tax_code or "").strip()
        clean_reason = str(reason or "").strip()
        clean_po = str(po_no).strip() if po_no else None
        if not tc or not clean_reason:
            raise LedgerFailure("validation_failed", "supplier_tax_code and reason are required")
        if not self.approvals_db.is_file():
            raise LedgerFailure("tool_error", f"approvals.db not found at {self.approvals_db}")

        request_id = f"pay_{uuid.uuid4().hex[:12]}"
        apr_id = f"apr_{uuid.uuid4().hex[:12]}"
        created_at = now_vn().isoformat(timespec="seconds")

        with closing(self._connect()) as conn:
            sup = conn.execute("SELECT name FROM suppliers WHERE tax_code = ?", (tc,)).fetchone()
            if sup is None:
                raise LedgerFailure("not_found", f"Supplier {tc} not found")
            supplier_name = sup["name"]
            self._check_po_for_payment(conn, clean_po, tc, clean_amount)
            if clean_po:
                existing = conn.execute(
                    "SELECT request_id, approval_id, status, created_by, created_at FROM payment_requests "
                    "WHERE po_no = ? AND supplier_tax_code = ? AND amount = ? AND status = 'pending_approval' LIMIT 1",
                    (clean_po, tc, clean_amount),
                ).fetchone()
                if existing is not None:
                    return {
                        "request_id": existing["request_id"],
                        "approval_id": existing["approval_id"],
                        "po_no": clean_po,
                        "supplier_tax_code": tc,
                        "supplier_name": supplier_name,
                        "amount": clean_amount,
                        "status": existing["status"],
                        "created_by": existing["created_by"],
                        "created_at": existing["created_at"],
                        "idempotent": True,
                    }

            if clean_amount <= PAYMENT_APPROVAL_THRESHOLD_VND:
                row = conn.execute(
                    "SELECT employee_id FROM employees WHERE department='finance' AND role='manager' "
                    "AND status='active' LIMIT 1"
                ).fetchone()
                approver_user_id, approver_role = (row["employee_id"] if row else "emp_004"), "manager"
                if approver_user_id == identity.user_id:
                    dir_row = conn.execute(
                        "SELECT employee_id FROM employees WHERE role='director' AND status='active' LIMIT 1"
                    ).fetchone()
                    approver_user_id, approver_role = (dir_row["employee_id"] if dir_row else "emp_001"), "director"
            else:
                row = conn.execute(
                    "SELECT employee_id FROM employees WHERE role='director' AND status='active' LIMIT 1"
                ).fetchone()
                approver_user_id, approver_role = (row["employee_id"] if row else "emp_001"), "director"

            payload = json.dumps(
                {
                    "request_id": request_id,
                    "po_no": clean_po,
                    "supplier_tax_code": tc,
                    "supplier_name": supplier_name,
                    "amount": clean_amount,
                    "reason": clean_reason,
                },
                ensure_ascii=False,
            )
            conn.execute("ATTACH DATABASE ? AS apr_db", (str(self.approvals_db),))
            try:
                has_apr = conn.execute(
                    "SELECT name FROM apr_db.sqlite_master WHERE type='table' AND name='approvals'"
                ).fetchone()
                if not has_apr:
                    raise LedgerFailure("tool_error", "approvals table missing in approvals.db")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO payment_requests "
                    "(request_id, approval_id, po_no, supplier_tax_code, "
                    "amount, reason, status, created_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?)",
                    (request_id, apr_id, clean_po, tc, clean_amount, clean_reason, identity.user_id, created_at),
                )
                conn.execute(
                    "INSERT INTO apr_db.approvals "
                    "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
                    "status, created_at, decided_at, decision_note) "
                    "VALUES (?, ?, 'payment_request', ?, ?, ?, ?, 'pending_approval', ?, NULL, NULL)",
                    (
                        apr_id,
                        run_id,
                        f"Đề xuất thanh toán {supplier_name}",
                        payload,
                        identity.user_id,
                        approver_user_id,
                        created_at,
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute("DETACH DATABASE apr_db")

        return {
            "request_id": request_id,
            "approval_id": apr_id,
            "po_no": clean_po,
            "supplier_tax_code": tc,
            "supplier_name": supplier_name,
            "amount": clean_amount,
            "status": "pending_approval",
            "approver_user_id": approver_user_id,
            "approver_role": approver_role,
            "created_by": identity.user_id,
            "created_at": created_at,
        }

    def _dispatch(self, name: str, identity: Identity, run_id: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        if name == "get_po":
            return self._get_po(kwargs.get("po_no", ""))
        if name == "get_receipt":
            return self._get_receipt(kwargs.get("receipt_no"), kwargs.get("po_no"))
        if name == "find_invoice":
            return self._find_invoice(kwargs.get("supplier_tax_code", ""), kwargs.get("invoice_no", ""))
        if name == "get_supplier":
            return self._get_supplier(kwargs.get("tax_code", ""))
        if name == "create_entry":
            return self._create_entry(kwargs.get("entries") or [], kwargs.get("entry_date"))
        if name == "create_payment_request":
            return self._create_payment_request(
                identity,
                run_id,
                kwargs.get("supplier_tax_code", ""),
                kwargs.get("amount"),
                kwargs.get("reason", ""),
                kwargs.get("po_no"),
            )
        raise LedgerFailure("policy_denied", f"Tool '{name}' is outside the ledger_mcp allowlist")

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Identity | None,
        run_id: str = "run_ledger",
        **kwargs: Any,
    ) -> dict[str, Any]:
        tool_name = name.removeprefix(f"{SERVER}.")
        action = "write" if tool_name in WRITE_TOOLS else "read"
        uid = identity.user_id if isinstance(identity, Identity) else (identity or {}).get("user_id")
        try:
            verified = self._verify_identity(identity, tool_name)
            if tool_name not in READ_TOOLS and tool_name not in WRITE_TOOLS:
                raise LedgerFailure("policy_denied", f"Tool '{tool_name}' is outside the ledger_mcp allowlist")
            retries = self.max_retries if tool_name in READ_TOOLS else 0
            last_failure: LedgerFailure | None = None
            for _attempt in range(retries + 1):
                try:
                    pool = ThreadPoolExecutor(max_workers=1)
                    future = pool.submit(self._dispatch, tool_name, verified, run_id, kwargs)
                    try:
                        result = future.result(timeout=self.timeout)
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
                    self._record_audit(run_id, verified.user_id, tool_name, action, "allow", "ok")
                    return result
                except TimeoutError:
                    last_failure = LedgerFailure(
                        "tool_timeout", "Ledger tool timed out", retryable=(tool_name in READ_TOOLS)
                    )
                except LedgerFailure as exc:
                    last_failure = exc
                    if not exc.retryable:
                        break
                except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
                    last_failure = LedgerFailure("validation_failed", str(exc))
                    break
                except sqlite3.OperationalError:
                    last_failure = LedgerFailure(
                        "tool_error", "Ledger database temporarily unavailable", retryable=(tool_name in READ_TOOLS)
                    )
            assert last_failure is not None
            raise last_failure
        except LedgerFailure as exc:
            self._record_audit(run_id, uid, tool_name, action, "deny", exc.code)
            return {"error": exc.to_error_info()}


def build_ledger_server(tools: LedgerTools) -> MCPServer:
    """Bọc `LedgerTools` thành MCP server; `identity` và `run_id` do harness gắn."""

    def get_po(identity: dict, run_id: str, po_no: str) -> dict[str, Any]:
        """Read purchase order details and line items by PO number."""
        return tools.call("get_po", identity, run_id=run_id, po_no=po_no)

    def get_receipt(
        identity: dict, run_id: str, receipt_no: str | None = None, po_no: str | None = None
    ) -> dict[str, Any]:
        """Read warehouse receipt quantities by receipt_no or po_no."""
        return tools.call("get_receipt", identity, run_id=run_id, receipt_no=receipt_no, po_no=po_no)

    def find_invoice(identity: dict, run_id: str, supplier_tax_code: str, invoice_no: str) -> dict[str, Any]:
        """Check whether an invoice already exists in the ledger by supplier tax code and invoice number."""
        return tools.call(
            "find_invoice", identity, run_id=run_id, supplier_tax_code=supplier_tax_code, invoice_no=invoice_no
        )

    def get_supplier(identity: dict, run_id: str, tax_code: str) -> dict[str, Any]:
        """Read registered supplier profile and bank account details by tax code."""
        return tools.call("get_supplier", identity, run_id=run_id, tax_code=tax_code)

    def create_entry(identity: dict, run_id: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """Record proposed accounting journal entries in draft status only."""
        return tools.call("create_entry", identity, run_id=run_id, entries=entries)

    def create_payment_request(
        identity: dict,
        run_id: str,
        supplier_tax_code: str,
        amount: int,
        reason: str,
        po_no: str | None = None,
    ) -> dict[str, Any]:
        """Create a payment approval request in pending_approval status; never executes payment."""
        return tools.call(
            "create_payment_request",
            identity,
            run_id=run_id,
            supplier_tax_code=supplier_tax_code,
            amount=amount,
            reason=reason,
            po_no=po_no,
        )

    return build_server(
        SERVER,
        [get_po, get_receipt, find_invoice, get_supplier, create_entry, create_payment_request],
        instructions="Fictional ledger system of Go Moc Coffee. Every tool checks caller identity server-side.",
    )


class LedgerMCPClient:
    """Adapter phía harness cho `ledger_mcp` (hỗ trợ `inproc` và `stdio`)."""

    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        approvals_db: Path | str | None = None,
        trace: Tracer | None = None,
        transport: str = "inproc",
        server_tools: LedgerTools | None = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.trace = trace
        self.transport = transport
        raw_path = Path(data_dir)
        resolved_dir = raw_path.parent if raw_path.suffix == ".db" else raw_path
        if transport == "inproc":
            self.server_tools = server_tools or LedgerTools(
                resolved_dir,
                ledger_db=raw_path if raw_path.suffix == ".db" else None,
                approvals_db=approvals_db,
                audit_path=audit_path,
                trace=trace,
            )
            target = build_ledger_server(self.server_tools)
        elif transport == "stdio":
            self.server_tools = None
            target = stdio_params(
                "opsagent.mcp.ledger_mcp",
                "--data-dir",
                str(resolved_dir.resolve()),
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            )
        else:
            raise ValueError(f"Unknown MCP transport: {transport}")

        self.client = MCPClient(SERVER, target, timeout=15.0, no_retry=WRITE_TOOLS, on_call=self._record)

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Identity,
        run_id: str = "run_ledger",
        **kwargs: Any,
    ) -> dict[str, Any]:
        ident_dict = identity.model_dump() if isinstance(identity, Identity) else dict(identity)
        args = {"identity": ident_dict, "run_id": run_id, **{k: v for k, v in kwargs.items() if v is not None}}
        clean_name = name.removeprefix(f"{SERVER}.").removeprefix("ledger-mcp.")
        return self.client.call(clean_name, args, context={"run_id": run_id})

    def _record(self, record: dict[str, Any]) -> None:
        if self.trace is None:
            return
        ident = record["arguments"].get("identity") or {}
        arguments = {k: v for k, v in record["arguments"].items() if k not in {"identity", "run_id"}}
        self.trace.span(
            run_id=record["run_id"],
            kind="mcp",
            name=f"{record['server']}.{record['tool']}",
            user_id=ident.get("user_id"),
            role=ident.get("role"),
            department=ident.get("department"),
            input=arguments,
            output=record["result"],
            duration_ms=record["duration_ms"],
            attempt=record["attempt"],
            transport=self.transport,
        )

    def close(self) -> None:
        self.client.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="ledger_mcp stdio server (fictional data)")
    parser.add_argument("--data-dir", default="var")
    args = parser.parse_args(argv)
    build_ledger_server(LedgerTools(args.data_dir)).run("stdio")


if __name__ == "__main__":
    main()
