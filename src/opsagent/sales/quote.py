"""Tính giá, yêu cầu duyệt và xuất báo giá DOCX cho UC-05."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape
from zipfile import ZipFile

from pydantic import BaseModel, Field

from opsagent.core.schemas import ApprovalRequest
from opsagent.policy import audit
from opsagent.sales.crm import SalesError
from opsagent.scheduler.store import ApprovalStore

DATA = Path(__file__).resolve().parents[3] / "data" / "sales"
DOC = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class QuoteLine(BaseModel):
    sku: str = Field(min_length=1, max_length=32)
    quantity: int = Field(gt=0, le=10000, strict=True)


class QuoteForm(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    items: list[QuoteLine] = Field(min_length=1, max_length=25)
    discount: int | None = Field(default=None, ge=0, le=100, strict=True)


def catalog():
    return json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))


def quote_amounts(form, tier, policy):
    if tier not in policy["discounts"]:
        raise SalesError("validation_failed", "Cấp khách hàng không hợp lệ.")
    lines = []
    for line in form.items:
        sku = line.sku.strip().upper()
        item = policy["prices"].get(sku)
        if item is None:
            raise SalesError("not_found", f"Không tìm thấy SKU {line.sku} trong bảng giá.")
        unit_price = item["unit_price"]
        lines.append(item | {"sku": sku, "quantity": line.quantity, "amount": unit_price * line.quantity})
    standard = policy["discounts"][tier]
    discount = standard if form.discount is None else form.discount
    limit = max(standard, policy["sales_limit"])
    if discount < standard or discount > policy["maximum_discount"]:
        raise SalesError("validation_failed", "Chiết khấu nằm ngoài chính sách của cấp khách.")
    subtotal = sum(line["amount"] for line in lines)
    deducted = int((Decimal(subtotal * discount) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return {
        "lines": lines,
        "subtotal": subtotal,
        "discount": discount,
        "discount_amount": deducted,
        "total": subtotal - deducted,
        "requires_approval": discount > limit,
    }


def prepare(db_dir, identity, run_id, form, customer, *, request_approval=True, audit_path=None):
    policy = catalog()
    amounts = quote_amounts(form, customer["tier"], policy)
    quote = amounts | {"customer_id": form.customer_id, "customer_name": customer["name"]}
    canonical = json.dumps([identity.user_id, quote, customer.get("email") or ""], sort_keys=True, ensure_ascii=False)
    quote_id = "quote_" + hashlib.sha256(canonical.encode()).hexdigest()[:32]
    quote["quote_id"] = quote_id
    if not quote.pop("requires_approval"):
        return quote | {"status": "ready"}
    approvals = ApprovalStore(Path(db_dir) / "approvals.db")
    approval_id = "apr_" + quote_id
    record = approvals.get(approval_id)
    if record is None:
        if not request_approval:
            raise SalesError("validation_failed", "Cần phê duyệt báo giá cho thông tin khách hiện tại.")
        managers = sales_managers(db_dir, identity.user_id)
        if not managers:
            raise SalesError("not_found", "Chưa có trưởng phòng Sales hoặc giám đốc đủ điều kiện duyệt.")
        try:
            approvals.add(
                ApprovalRequest(
                    approval_id=approval_id,
                    run_id=run_id,
                    kind="sales_quote",
                    title=f"Duyệt chiết khấu báo giá {quote_id}",
                    payload=quote,
                    requested_by=identity.user_id,
                    approver_user_id=managers[0],
                )
            )
        except sqlite3.IntegrityError:
            record = approvals.get(approval_id)
            if record is None:
                raise
        else:
            record = approvals.get(approval_id)
    if record.status == "pending_approval" and request_approval:
        managers = sales_managers(db_dir, identity.user_id)
        if record.approver_user_id not in managers:
            if not managers:
                raise SalesError("not_found", "Chưa có trưởng phòng Sales thay thế để duyệt.")
            if approvals.reassign_pending(approval_id, record.approver_user_id, managers[0]):
                audit.append(
                    run_id=run_id,
                    user_id=identity.user_id,
                    agent="sales",
                    tool="sheets_mcp.prepare_quote",
                    resource="sales.quote",
                    action="reassign",
                    decision="allow",
                    reason=f"{approval_id}: {record.approver_user_id} -> {managers[0]}",
                    path=audit_path,
                )
            record = approvals.get(approval_id)
    status = {"approved": "ready", "pending_approval": "waiting_approval"}.get(record.status, record.status)
    return quote | {"status": status, "approval_id": approval_id}


def sales_managers(db_dir, requester):
    """Người duyệt chiết khấu: trưởng phòng Sales khác người lập; không còn ai thì giám đốc (T10)."""
    path = Path(db_dir) / "hr.db"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path)) as conn:
        rows = conn.execute(
            "SELECT employee_id FROM employees WHERE department='sales' AND role='manager' "
            "AND status='active' AND employee_id<>? ORDER BY employee_id",
            (requester,),
        ).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT employee_id FROM employees WHERE role='director' AND status='active' "
                "AND employee_id<>? ORDER BY employee_id",
                (requester,),
            ).fetchall()
        return [row[0] for row in rows]


def docx(quote):
    lines = "\n".join(
        f"{x['sku']} | {x['name']} | {x['quantity']} × {x['unit_price']:,} = {x['amount']:,}" for x in quote["lines"]
    )
    content = (DATA / "quote-template.txt").read_text(encoding="utf-8").format(**(quote | {"lines": lines}))
    # Loại ký tự ngoài tập XML 1.0 trước khi ghi dữ liệu vào DOCX.
    content = re.sub(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", "", content)
    paragraphs = "".join(
        f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>' for line in content.splitlines()
    )
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
        )
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{DOC}"><w:body>{paragraphs}</w:body></w:document>')
    return stream.getvalue()


def save_file(db_dir, filename, content):
    folder = Path(db_dir) / "quotes"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / filename
    with NamedTemporaryFile(dir=folder, delete=False) as scratch:
        temporary = Path(scratch.name)
        scratch.write(content)
    try:
        temporary.replace(dest)
    finally:
        temporary.unlink(missing_ok=True)
    return filename
