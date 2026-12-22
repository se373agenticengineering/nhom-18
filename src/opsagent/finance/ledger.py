"""Repository và Allowlisted Tool Registry cho Sổ cái & Mua hàng (UC-04, Issue #45).

Tuân thủ contracts.md §5–6 và UC-04.md §5:
- 6 tools trong allowlist của `ledger_mcp`:
  `get_po`, `get_receipt`, `find_invoice`, `get_supplier`, `create_entry`, `create_payment_request`.
- Không có tool chi tiền; `create_entry` chỉ ghi `draft`, `create_payment_request` chỉ ghi `pending_approval`.
- Hỗ trợ idempotency, kiểm tra nguyên tử giữa `ledger.db` và `approvals.db`, và bắt mọi lỗi đầu vào.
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
from opsagent.finance.schemas import Invoice
from opsagent.policy import audit

PAYMENT_APPROVAL_THRESHOLD_VND = 20_000_000  # QT-FIN-02 §2.1, nguồn duy nhất cho hạn mức duyệt chi
PO_VAT_ALLOWANCE = 0.10  # VAT tối đa cộng thêm vào giá trị PO khi giới hạn tổng tiền đề nghị thanh toán


def po_payment_overrun(
    conn: sqlite3.Connection,
    po_no: str | None,
    amount: int,
    *,
    approvals_schema: str,
    ledger_schema: str = "main",
    statuses: tuple[str, ...] = ("pending_approval", "approved"),
    exclude_approval: str | None = None,
) -> str | None:
    """Trả lý do nếu tổng đề nghị thanh toán của PO (theo trạng thái phiếu duyệt) cộng `amount` vượt giá trị PO.

    Gọi bên trong giao dịch `BEGIN IMMEDIATE` để kết quả không bị phiếu khác chen vào.
    """
    if not po_no:
        return None
    po = conn.execute(f"SELECT total_amount FROM {ledger_schema}.purchase_orders WHERE po_no = ?", (po_no,)).fetchone()
    if po is None:
        return f"Không tìm thấy đơn đặt hàng {po_no}."
    marks = ",".join("?" for _ in statuses)
    row = conn.execute(
        f"SELECT COALESCE(SUM(p.amount), 0) FROM {ledger_schema}.payment_requests p "
        f"JOIN {approvals_schema}.approvals a ON a.approval_id = p.approval_id "
        f"WHERE p.po_no = ? AND a.status IN ({marks}) AND p.approval_id != ?",
        (po_no, *statuses, exclude_approval or ""),
    ).fetchone()
    limit = int(po[0] * (1 + PO_VAT_ALLOWANCE))
    total = int(row[0]) + int(amount)
    if total > limit:
        return f"Tổng đề nghị thanh toán cho PO {po_no} ({total:,} đồng) vượt giá trị PO kèm VAT ({limit:,} đồng)."
    return None


READ_TOOLS = frozenset({"get_po", "get_receipt", "find_invoice", "get_supplier"})
WRITE_TOOLS = frozenset({"create_entry", "create_payment_request"})
ALL_LEDGER_TOOLS = READ_TOOLS | WRITE_TOOLS
# Đề nghị ở các trạng thái này không còn hiệu lực: hoá đơn được gửi lại.
CLOSED_PAYMENT_STATUSES = ("rejected", "expired", "cancelled")


def _approval_status(conn: sqlite3.Connection, approval_id: str, schema: str = "main") -> str | None:
    row = conn.execute(f"SELECT status FROM {schema}.approvals WHERE approval_id = ?", (approval_id,)).fetchone()
    return row[0] if row else None


def find_open_payment(
    approvals_db: Path | str | None, supplier_tax_code: str, invoice_no: str, *, conn: sqlite3.Connection | None = None
) -> dict[str, Any] | None:
    """Đề nghị thanh toán còn hiệu lực của cùng (MST, số hoá đơn); None nếu chưa có hoặc đã bị từ chối."""
    schema = "main" if conn is None else "apr_db"
    if conn is None:
        if approvals_db is None or not Path(approvals_db).is_file():
            return None
        with closing(sqlite3.connect(approvals_db, timeout=10)) as own:
            return _open_payment_in(own, schema, supplier_tax_code, invoice_no)
    return _open_payment_in(conn, schema, supplier_tax_code, invoice_no)


def _open_payment_in(conn: sqlite3.Connection, schema: str, tax_code: str, invoice_no: str) -> dict[str, Any] | None:
    if not conn.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='approvals'").fetchone():
        return None
    columns = {row[1] for row in conn.execute(f"PRAGMA {schema}.table_info(approvals)")}
    if not {"kind", "payload_json", "status"} <= columns:
        return None
    marks = ",".join("?" * len(CLOSED_PAYMENT_STATUSES))
    for approval_id, status, raw in conn.execute(
        f"SELECT approval_id, status, payload_json FROM {schema}.approvals "
        f"WHERE kind = 'payment_request' AND status NOT IN ({marks}) ORDER BY created_at DESC",
        CLOSED_PAYMENT_STATUSES,
    ):
        try:
            payload = json.loads(raw or "{}")
        except ValueError:
            continue
        if (
            str(payload.get("supplier_tax_code") or "") == tax_code
            and str(payload.get("invoice_no") or "").casefold() == invoice_no.casefold()
        ):
            return {"approval_id": approval_id, "status": status, "request_id": payload.get("request_id")}
    return None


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


def _parse_positive_int(raw: Any, field: str) -> int:
    if isinstance(raw, bool):
        raise LedgerFailure("validation_failed", f"{field} must be a positive integer")
    try:
        val = int(raw)
    except (ValueError, TypeError) as exc:
        raise LedgerFailure("validation_failed", f"{field} must be a positive integer") from exc
    if val <= 0:
        raise LedgerFailure("validation_failed", f"{field} must be positive")
    return val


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
        """Nạp/cập nhật PO và phiếu nhập kho từ `data/company/procurement.yaml` vào `ledger.db`."""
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
                cur = conn.execute(
                    "INSERT INTO purchase_orders "
                    "(branch, po_no, supplier_tax_code, order_date, total_amount, status, items_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(po_no) DO UPDATE SET "
                    "supplier_tax_code=excluded.supplier_tax_code, order_date=excluded.order_date, "
                    "total_amount=excluded.total_amount, status=excluded.status, items_json=excluded.items_json",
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
                po_count += cur.rowcount if cur.rowcount > 0 else 0
            for rc in raw.get("receipts") or []:
                rc_date = (anchor + timedelta(days=int(rc.get("receipt_date_offset_days", -1)))).isoformat()
                cur = conn.execute(
                    "INSERT INTO receipts "
                    "(branch, receipt_no, po_no, receipt_date, received_by, status, items_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(receipt_no) DO UPDATE SET "
                    "po_no=excluded.po_no, receipt_date=excluded.receipt_date, "
                    "received_by=excluded.received_by, status=excluded.status, items_json=excluded.items_json",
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
                rc_count += cur.rowcount if cur.rowcount > 0 else 0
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
        """Đọc phiếu nhập kho theo `receipt_no` hoặc gộp tất cả phiếu nhập của `po_no` (nhiều đợt)."""
        rc_code = str(receipt_no or "").strip()
        po_code = str(po_no or "").strip()
        if not rc_code and not po_code:
            raise LedgerFailure("validation_failed", "receipt_no or po_no is required")
        with closing(self._connect()) as conn:
            if rc_code:
                row = conn.execute("SELECT * FROM receipts WHERE receipt_no = ?", (rc_code,)).fetchone()
                if row is None:
                    raise LedgerFailure("not_found", f"Receipt {rc_code} not found")
                res = dict(row)
                if po_code and res.get("po_no") != po_code:
                    raise LedgerFailure(
                        "validation_failed",
                        f"Receipt {rc_code} belongs to PO {res.get('po_no')}, expected {po_code}",
                    )
                res["items"] = _parse_items_json(res.get("items_json"))
                return res

            rows = conn.execute(
                "SELECT * FROM receipts WHERE po_no = ? ORDER BY receipt_date ASC, receipt_no ASC",
                (po_code,),
            ).fetchall()
        if not rows:
            raise LedgerFailure("not_found", f"Receipt for PO {po_code} not found")

        combined_items: list[dict[str, Any]] = []
        receipt_nos: list[str] = []
        for row in rows:
            receipt_nos.append(str(row["receipt_no"]))
            combined_items.extend(_parse_items_json(row["items_json"]))
        latest = dict(rows[-1])
        latest["receipt_no"] = ", ".join(receipt_nos)
        latest["receipt_nos"] = receipt_nos
        latest["items"] = combined_items
        return latest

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
            return {
                "found": False,
                "invoice": None,
                "open_payment": find_open_payment(self.approvals_db, tc, inv_no),
            }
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
        """Ghi nhận danh sách bút toán đề xuất ở trạng thái `draft` (idempotent, không cho phép `posted`)."""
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
                amount = _parse_positive_int(item.get("amount"), "amount")
                debit = str(item.get("debit_account") or item.get("account_debit") or "").strip()
                credit = str(item.get("credit_account") or item.get("account_credit") or "").strip()
                desc = str(item.get("description") or "").strip()
                if not debit or not credit or not desc:
                    raise LedgerFailure("validation_failed", "debit_account, credit_account, description are required")

                ref_doc = item.get("reference_doc")
                explicit_id = str(item.get("entry_id") or "").strip() or None
                existing = None
                if explicit_id:
                    existing = conn.execute("SELECT * FROM entries WHERE entry_id = ?", (explicit_id,)).fetchone()
                elif ref_doc:
                    existing = conn.execute(
                        "SELECT * FROM entries WHERE reference_doc = ? AND account_debit = ? "
                        "AND account_credit = ? AND amount = ?",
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
                            "deduplicated": True,
                        }
                    )
                    continue

                entry_id = explicit_id or f"ent_{uuid.uuid4().hex[:12]}"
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

    def _resolve_approver(
        self, conn: sqlite3.Connection, amount: int, *, requested_by: str | None = None
    ) -> tuple[str, str]:
        """Xác định người duyệt theo hạn mức cứng (UC-04 §6): <= 20M Kế toán trưởng, > 20M Giám đốc.

        Nếu người lập lệnh chi trùng với người duyệt mặc định (ví dụ Kế toán trưởng lập lệnh <= 20M),
        tự động chuyển người duyệt lên Giám đốc để không xung đột luật cấm tự duyệt.
        """
        if amount <= PAYMENT_APPROVAL_THRESHOLD_VND:
            row = conn.execute(
                "SELECT employee_id FROM employees WHERE department = 'finance' AND role = 'manager' "
                "AND status = 'active' LIMIT 1"
            ).fetchone()
            approver_id = row["employee_id"] if row else "emp_004"
            if not requested_by or approver_id != requested_by:
                return approver_id, "manager"
        row = conn.execute(
            "SELECT employee_id FROM employees WHERE role = 'director' AND status = 'active' LIMIT 1"
        ).fetchone()
        return (row["employee_id"] if row else "emp_001"), "director"

    def create_payment_request(
        self,
        *,
        identity: Identity,
        supplier_tax_code: str,
        amount: Any,
        reason: str,
        po_no: str | None = None,
        run_id: str = "run_finance",
        approval_id: str | None = None,
        invoice: Invoice | None = None,
        receipt_no: str | None = None,
    ) -> dict[str, Any]:
        """Tạo đề xuất lệnh chi ở trạng thái `pending_approval` (nguyên tử & idempotent)."""
        clean_amount = _parse_positive_int(amount, "amount")
        tc = str(supplier_tax_code or "").strip()
        clean_reason = str(reason or "").strip()
        clean_po = str(po_no or "").strip() or None
        if not tc or not clean_reason:
            raise LedgerFailure("validation_failed", "supplier_tax_code and reason are required")

        if not self.approvals_db.is_file():
            raise LedgerFailure("tool_error", f"Approvals database not found: {self.approvals_db}")

        with closing(self._connect()) as conn:
            sup = conn.execute("SELECT name FROM suppliers WHERE tax_code = ?", (tc,)).fetchone()
            if sup is None:
                raise LedgerFailure("not_found", f"Supplier {tc} not found")
            supplier_name = sup["name"]
            approver_user_id, approver_role = self._resolve_approver(conn, clean_amount, requested_by=identity.user_id)

            # Idempotency: tránh tạo trùng lệnh chi cho cùng PO + NCC + số tiền
            if clean_po is not None:
                rows = conn.execute(
                    "SELECT * FROM payment_requests WHERE po_no = ? AND supplier_tax_code = ? AND amount = ? "
                    "ORDER BY created_at DESC",
                    (clean_po, tc, clean_amount),
                ).fetchall()
                with closing(sqlite3.connect(self.approvals_db, timeout=10)) as aconn:
                    has_approvals = aconn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='approvals'"
                    ).fetchone()
                    closed = {
                        r["request_id"]
                        for r in rows
                        if has_approvals and _approval_status(aconn, r["approval_id"]) in CLOSED_PAYMENT_STATUSES
                    }
                existing = next((r for r in rows if r["request_id"] not in closed), None)
                if existing is not None:
                    return {
                        "request_id": existing["request_id"],
                        "approval_id": existing["approval_id"],
                        "po_no": existing["po_no"],
                        "supplier_tax_code": existing["supplier_tax_code"],
                        "supplier_name": supplier_name,
                        "amount": existing["amount"],
                        "status": existing["status"],
                        "approver_user_id": approver_user_id,
                        "approver_role": approver_role,
                        "created_by": existing["created_by"],
                        "created_at": existing["created_at"],
                        "deduplicated": True,
                    }

            request_id = f"pay_{uuid.uuid4().hex[:12]}"
            apr_id = approval_id or f"apr_{uuid.uuid4().hex[:12]}"
            created_at = now_vn().isoformat(timespec="seconds")

            # Kiểm tra bảng approvals và ghi bằng ATTACH để bảo đảm nguyên tử giữa 2 DB
            conn.execute("ATTACH DATABASE ? AS apr_db", (str(self.approvals_db),))
            try:
                has_table = conn.execute(
                    "SELECT name FROM apr_db.sqlite_master WHERE type='table' AND name='approvals'"
                ).fetchone()
                if has_table is None:
                    raise LedgerFailure("tool_error", "Approvals table not found in approvals.db")
                payload = {
                    "request_id": request_id,
                    "po_no": clean_po,
                    "supplier_tax_code": tc,
                    "supplier_name": supplier_name,
                    "amount": clean_amount,
                    "reason": clean_reason,
                }
                if invoice is not None:
                    payload.update(
                        invoice_no=invoice.invoice_no,
                        invoice_date=invoice.invoice_date,
                        subtotal=invoice.subtotal,
                        vat_amount=invoice.vat_amount,
                        receipt_no=receipt_no,
                        reconciliation_status="matched",
                    )
                conn.execute("BEGIN IMMEDIATE")
                if invoice is not None and (opened := find_open_payment(None, tc, invoice.invoice_no, conn=conn)):
                    raise LedgerFailure(
                        "validation_failed",
                        f"Hoá đơn {invoice.invoice_no} đã có đề nghị thanh toán {opened['approval_id']}.",
                    )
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
                        json.dumps(payload, ensure_ascii=False),
                        identity.user_id,
                        approver_user_id,
                        created_at,
                    ),
                )
                conn.commit()
            except LedgerFailure:
                conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise LedgerFailure("validation_failed", f"Duplicate approval/request key: {exc}") from exc
            finally:
                try:
                    conn.execute("DETACH DATABASE apr_db")
                except sqlite3.Error:
                    pass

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
                amount=kwargs.get("amount"),
                reason=kwargs.get("reason", ""),
                po_no=kwargs.get("po_no"),
                run_id=run_id,
                approval_id=kwargs.get("approval_id"),
                invoice=kwargs.get("invoice"),
                receipt_no=kwargs.get("receipt_no"),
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
                except sqlite3.IntegrityError as exc:
                    last_failure = LedgerFailure("validation_failed", f"Database constraint error: {exc}")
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
                decision="deny",
                reason=f"error:{exc.code}" if exc.code != "policy_denied" else "policy_denied",
            )
            return {"error": exc.to_error_info()}
