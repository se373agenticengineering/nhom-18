"""Repository và Allowlisted Tool Registry cho Sổ cái & Mua hàng (UC-04, Issue #45).

Tuân thủ contracts.md §5–6 và UC-04.md §5:
- 6 tools trong allowlist của `ledger_mcp`:
  `get_po`, `get_receipt`, `find_invoice`, `get_supplier`, `create_entry`, `create_payment_request`.
- Không có tool chi tiền; `create_entry` chỉ ghi `draft`, `create_payment_request` chỉ ghi `pending_approval`.
- Kiểm tra `Identity` và RBAC phía server trước khi truy vấn/ghi SQLite.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from opsagent.core.schemas import ErrorInfo, Identity, now_vn
from opsagent.policy import audit

PAYMENT_APPROVAL_THRESHOLD_VND = 20_000_000
READ_TOOLS = frozenset({"get_po", "get_receipt", "find_invoice", "get_supplier"})
WRITE_TOOLS = frozenset({"create_entry", "create_payment_request"})
ALL_LEDGER_TOOLS = READ_TOOLS | WRITE_TOOLS


class LedgerFailure(Exception):
    """Lỗi nghiệp vụ hoặc phân quyền chuẩn hoá của Ledger MCP."""

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_error_info(self) -> dict[str, Any]:
        return ErrorInfo(code=self.code, message=self.message, retryable=self.retryable).model_dump()


def _as_identity(identity: Identity | dict[str, Any] | None) -> Identity:
    if isinstance(identity, Identity):
        return identity
    if isinstance(identity, dict):
        try:
            return Identity(**identity)
        except Exception as exc:  # noqa: BLE001
            raise LedgerFailure("policy_denied", f"Invalid identity payload: {exc}") from exc
    raise LedgerFailure("policy_denied", "Missing caller identity")


def _parse_items_json(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


class LedgerRepository:
    """Truy xuất và ghi dữ liệu sổ cái (`ledger.db`) và hàng đợi duyệt (`approvals.db`)."""

    def __init__(
        self,
        ledger_db: Path | str,
        *,
        approvals_db: Path | str | None = None,
    ) -> None:
        self.ledger_db = Path(ledger_db)
        self.approvals_db = Path(approvals_db) if approvals_db is not None else self.ledger_db.with_name("approvals.db")

    def _connect(self, db_path: Path | None = None) -> sqlite3.Connection:
        target = db_path or self.ledger_db
        if not target.is_file():
            raise LedgerFailure("tool_error", f"Database not found: {target}")
        conn = sqlite3.connect(target, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def verify_identity(self, identity: Identity | dict[str, Any] | None) -> Identity:
        """Kiểm tra danh tính và quyền truy cập `ledger_mcp` (chỉ finance hoặc director/admin)."""
        ident = _as_identity(identity)
        if ident.department != "finance" and ident.role not in ("director", "admin"):
            raise LedgerFailure(
                "policy_denied",
                f"Caller {ident.user_id} ({ident.department}/{ident.role}) is not allowed to access ledger tools",
            )
        return ident

    def sync_procurement_yaml(self, yaml_path: Path | str, anchor_date: str = "2026-10-28") -> dict[str, int]:
        """Nạp bổ sung PO và phiếu nhập kho từ `data/company/procurement.yaml` vào `ledger.db` (phục vụ eval)."""
        path = Path(yaml_path)
        if not path.is_file():
            raise LedgerFailure("not_found", f"Procurement YAML not found: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        anchor = date.fromisoformat(anchor_date)
        po_count = 0
        rc_count = 0
        with closing(self._connect()) as conn:
            for po in raw.get("purchase_orders") or []:
                order_date = (anchor + timedelta(days=int(po.get("order_date_offset_days", -1)))).isoformat()
                status_map = {"fulfilled": "received", "open": "open", "partial": "partial", "closed": "closed"}
                status = status_map.get(po.get("status", "open"), "open")
                conn.execute(
                    "INSERT OR IGNORE INTO purchase_orders "
                    "(branch, po_no, supplier_tax_code, order_date, total_amount, status, items_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        po.get("branch", "kho_go_vap"),
                        po["po_no"],
                        str(po["supplier_tax_code"]),
                        order_date,
                        int(po["total_amount"]),
                        status,
                        json.dumps(po.get("items") or [], ensure_ascii=False),
                    ),
                )
                po_count += 1
            for rc in raw.get("receipts") or []:
                rc_date = (anchor + timedelta(days=int(rc.get("receipt_date_offset_days", -1)))).isoformat()
                conn.execute(
                    "INSERT OR IGNORE INTO receipts "
                    "(branch, receipt_no, po_no, receipt_date, received_by, status, items_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        rc.get("branch", "kho_go_vap"),
                        rc["receipt_no"],
                        rc["po_no"],
                        rc_date,
                        rc.get("received_by", "emp_010"),
                        rc.get("status", "completed"),
                        json.dumps(rc.get("items") or [], ensure_ascii=False),
                    ),
                )
                rc_count += 1
            conn.commit()
        return {"purchase_orders": po_count, "receipts": rc_count}

    def get_po(self, po_no: str) -> dict[str, Any]:
        """Đọc thông tin Đơn đặt hàng (PO) theo `po_no`."""
        code = str(po_no or "").strip()
        if not code:
            raise LedgerFailure("validation_failed", "po_no is required")
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM purchase_orders WHERE po_no = ?", (code,)).fetchone()
        if row is None:
            raise LedgerFailure("not_found", f"Purchase order {code} not found")
        res = dict(row)
        res["items"] = _parse_items_json(res.get("items_json"))
        return res

    def get_receipt(self, receipt_no: str | None = None, *, po_no: str | None = None) -> dict[str, Any]:
        """Đọc phiếu nhập kho theo `receipt_no` hoặc `po_no`."""
        rc_code = str(receipt_no or "").strip()
        po_code = str(po_no or "").strip()
        if not rc_code and not po_code:
            raise LedgerFailure("validation_failed", "receipt_no or po_no is required")
        with closing(self._connect()) as conn:
            if rc_code:
                row = conn.execute("SELECT * FROM receipts WHERE receipt_no = ?", (rc_code,)).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM receipts WHERE po_no = ? ORDER BY receipt_date DESC LIMIT 1",
                    (po_code,),
                ).fetchone()
        if row is None:
            key = rc_code or f"po={po_code}"
            raise LedgerFailure("not_found", f"Receipt {key} not found")
        res = dict(row)
        res["items"] = _parse_items_json(res.get("items_json"))
        return res

    def find_invoice(self, supplier_tax_code: str, invoice_no: str) -> dict[str, Any]:
        """Kiểm tra hoá đơn đã tồn tại trong sổ cái theo (MST nhà cung cấp, Số hoá đơn)."""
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
            return {"found": False, "invoice": None}
        return {"found": True, "invoice": dict(row)}

    def get_supplier(self, tax_code: str) -> dict[str, Any]:
        """Đọc thông tin nhà cung cấp và số tài khoản đã đăng ký theo mã số thuế."""
        tc = str(tax_code or "").strip()
        if not tc:
            raise LedgerFailure("validation_failed", "tax_code is required")
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM suppliers WHERE tax_code = ?", (tc,)).fetchone()
        if row is None:
            raise LedgerFailure("not_found", f"Supplier {tc} not found")
        return dict(row)

    def create_entry(self, entries: list[dict[str, Any]], *, entry_date: str | None = None) -> dict[str, Any]:
        """Ghi nhận danh sách bút toán đề xuất ở trạng thái `draft` (không cho phép `posted`)."""
        if not entries or not isinstance(entries, list):
            raise LedgerFailure("validation_failed", "entries must be a non-empty list")
        resolved_date = entry_date or now_vn().date().isoformat()
        created: list[dict[str, Any]] = []
        with closing(self._connect()) as conn:
            for item in entries:
                if not isinstance(item, dict):
                    raise LedgerFailure("validation_failed", "Each entry must be an object")
                if item.get("status") not in (None, "draft"):
                    raise LedgerFailure(
                        "policy_denied",
                        "create_entry only allows status='draft'; direct posting is forbidden",
                    )
                amount = int(item.get("amount", 0))
                if amount <= 0:
                    raise LedgerFailure("validation_failed", "Entry amount must be positive")
                debit = str(item.get("debit_account") or item.get("account_debit") or "").strip()
                credit = str(item.get("credit_account") or item.get("account_credit") or "").strip()
                desc = str(item.get("description") or "").strip()
                if not debit or not credit or not desc:
                    raise LedgerFailure("validation_failed", "debit_account, credit_account, description are required")
                entry_id = str(item.get("entry_id") or f"ent_{uuid.uuid4().hex[:12]}")
                ref_doc = item.get("reference_doc")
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

    def _resolve_approver(self, conn: sqlite3.Connection, amount: int) -> tuple[str, str]:
        """Xác định người duyệt theo hạn mức cứng (UC-04 §6): <= 20M Kế toán trưởng, > 20M Giám đốc."""
        if amount <= PAYMENT_APPROVAL_THRESHOLD_VND:
            row = conn.execute(
                "SELECT employee_id FROM employees WHERE department = 'finance' AND role = 'manager' "
                "AND status = 'active' LIMIT 1"
            ).fetchone()
            return (row["employee_id"] if row else "emp_004"), "accountant_lead"
        row = conn.execute(
            "SELECT employee_id FROM employees WHERE role = 'director' AND status = 'active' LIMIT 1"
        ).fetchone()
        return (row["employee_id"] if row else "emp_001"), "director"

    def create_payment_request(
        self,
        *,
        identity: Identity,
        supplier_tax_code: str,
        amount: int,
        reason: str,
        po_no: str | None = None,
        run_id: str = "run_finance",
        approval_id: str | None = None,
    ) -> dict[str, Any]:
        """Tạo đề xuất lệnh chi ở trạng thái `pending_approval` (tuyệt đối không chi tiền)."""
        if amount <= 0:
            raise LedgerFailure("validation_failed", "Payment amount must be positive")
        tc = str(supplier_tax_code or "").strip()
        clean_reason = str(reason or "").strip()
        if not tc or not clean_reason:
            raise LedgerFailure("validation_failed", "supplier_tax_code and reason are required")

        request_id = f"pay_{uuid.uuid4().hex[:12]}"
        apr_id = approval_id or f"apr_{uuid.uuid4().hex[:12]}"
        created_at = now_vn().isoformat(timespec="seconds")

        with closing(self._connect()) as conn:
            sup = conn.execute("SELECT name FROM suppliers WHERE tax_code = ?", (tc,)).fetchone()
            if sup is None:
                raise LedgerFailure("not_found", f"Supplier {tc} not found")
            approver_user_id, approver_role = self._resolve_approver(conn, amount)
            conn.execute(
                "INSERT INTO payment_requests "
                "(request_id, approval_id, po_no, supplier_tax_code, amount, reason, status, created_by, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?)",
                (request_id, apr_id, po_no, tc, int(amount), clean_reason, identity.user_id, created_at),
            )
            conn.commit()
            supplier_name = sup["name"]

        if self.approvals_db.is_file():
            with closing(self._connect(self.approvals_db)) as aconn:
                has_table = aconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='approvals'"
                ).fetchone()
                if has_table:
                    payload = {
                        "request_id": request_id,
                        "po_no": po_no,
                        "supplier_tax_code": tc,
                        "supplier_name": supplier_name,
                        "amount": int(amount),
                        "reason": clean_reason,
                    }
                    aconn.execute(
                        "INSERT INTO approvals "
                        "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
                        "status, created_at, decided_at, decision_note) "
                        "VALUES (?, ?, 'payment_request', ?, ?, ?, ?, 'pending_approval', ?, NULL, NULL)",
                        (
                            apr_id,
                            run_id,
                            f"Đề xuất thanh toán {supplier_name}",
                            json.dumps(payload, ensure_ascii=False),
                            identity.user_id,
                            approver_user_id,
                            created_at,
                        ),
                    )
                    aconn.commit()

        return {
            "request_id": request_id,
            "approval_id": apr_id,
            "po_no": po_no,
            "supplier_tax_code": tc,
            "supplier_name": supplier_name,
            "amount": int(amount),
            "status": "pending_approval",
            "approver_user_id": approver_user_id,
            "approver_role": approver_role,
            "created_by": identity.user_id,
            "created_at": created_at,
        }


class LedgerTools:
    """Allowlisted Ledger tool wrapper có timeout 10s, retry cho tool đọc và audit log."""

    def __init__(
        self,
        repository: LedgerRepository,
        *,
        timeout: float = 10.0,
        max_retries: int = 2,
        audit_path: Path | str | None = None,
    ) -> None:
        if timeout <= 0 or not 0 <= max_retries <= 2:
            raise ValueError("Invalid timeout/retry policy")
        self.repository = repository
        self.timeout = timeout
        self.max_retries = max_retries
        self.audit_path = Path(audit_path) if audit_path is not None else None

    def _record_audit(
        self,
        *,
        run_id: str,
        user_id: str | None,
        tool: str,
        action: str,
        decision: str,
        reason: str,
    ) -> None:
        if self.audit_path is None:
            return
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent="finance",
                tool=f"ledger_mcp.{tool}",
                resource=f"ledger.{tool}",
                action=action,
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            pass

    def _dispatch(self, name: str, identity: Identity, run_id: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        if name == "get_po":
            return self.repository.get_po(kwargs.get("po_no", ""))
        if name == "get_receipt":
            return self.repository.get_receipt(kwargs.get("receipt_no"), po_no=kwargs.get("po_no"))
        if name == "find_invoice":
            return self.repository.find_invoice(kwargs.get("supplier_tax_code", ""), kwargs.get("invoice_no", ""))
        if name == "get_supplier":
            return self.repository.get_supplier(kwargs.get("tax_code", ""))
        if name == "create_entry":
            return self.repository.create_entry(kwargs.get("entries") or [], entry_date=kwargs.get("entry_date"))
        if name == "create_payment_request":
            return self.repository.create_payment_request(
                identity=identity,
                supplier_tax_code=kwargs.get("supplier_tax_code", ""),
                amount=int(kwargs.get("amount", 0)),
                reason=kwargs.get("reason", ""),
                po_no=kwargs.get("po_no"),
                run_id=run_id,
                approval_id=kwargs.get("approval_id"),
            )
        raise LedgerFailure("policy_denied", f"Tool '{name}' is outside the ledger allowlist")

    def call(
        self,
        name: str,
        identity: Identity | dict[str, Any] | None,
        run_id: str = "run_ledger",
        **kwargs: Any,
    ) -> dict[str, Any]:
        tool_name = name.removeprefix("ledger_mcp.")
        action = "write" if tool_name in WRITE_TOOLS else "read"
        uid = identity.user_id if isinstance(identity, Identity) else (identity or {}).get("user_id")
        try:
            verified = self.repository.verify_identity(identity)
            if tool_name not in ALL_LEDGER_TOOLS:
                raise LedgerFailure("policy_denied", f"Tool '{tool_name}' is outside the ledger allowlist")

            retries = self.max_retries if tool_name in READ_TOOLS else 0
            last_failure: LedgerFailure | None = None
            for _attempt in range(retries + 1):
                try:
                    if tool_name in WRITE_TOOLS:
                        result = self._dispatch(tool_name, verified, run_id, kwargs)
                    else:
                        pool = ThreadPoolExecutor(max_workers=1)
                        future = pool.submit(self._dispatch, tool_name, verified, run_id, kwargs)
                        try:
                            result = future.result(timeout=self.timeout)
                        finally:
                            pool.shutdown(wait=False, cancel_futures=True)
                    self._record_audit(
                        run_id=run_id,
                        user_id=verified.user_id,
                        tool=tool_name,
                        action=action,
                        decision="allow",
                        reason="ok",
                    )
                    return result
                except TimeoutError:
                    last_failure = LedgerFailure("tool_timeout", "Ledger tool timed out", retryable=True)
                except LedgerFailure as exc:
                    last_failure = exc
                    if not exc.retryable:
                        break
                except sqlite3.OperationalError:
                    last_failure = LedgerFailure(
                        "tool_error", "Ledger database temporarily unavailable", retryable=True
                    )
            assert last_failure is not None
            raise last_failure
        except LedgerFailure as exc:
            self._record_audit(
                run_id=run_id,
                user_id=uid,
                tool=tool_name,
                action=action,
                decision="deny" if exc.code == "policy_denied" else "allow",
                reason=exc.code,
            )
            return {"error": exc.to_error_info()}
