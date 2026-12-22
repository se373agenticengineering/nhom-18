"""Bảng `department.action` → tool, tham số bắt buộc và câu tóm tắt cho người dùng.

Tên action lấy đúng từ `agents/<dept>/agent.yaml`; quyền lấy từ mục `actions:` của
`config/policy.yaml`. Giao diện không có action riêng.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Action không đăng ký handler ở đây: tool chưa có server / truy vấn, hoặc do handler riêng của agent xử lý
# (marketing.generate_content_plan chạy qua marketing_handler và phiếu duyệt riêng).
MISSING = frozenset(
    {"hr.list_approved_leave", "hr.get_payroll", "finance.list_payables_due", "marketing.generate_content_plan"}
)


@dataclass(frozen=True)
class ActionSpec:
    name: str  # "ops.create_stock_request"
    service: str  # inventory | ledger | crm | hr | finance
    tool: str  # tên tool hoặc phương thức workflow
    required: tuple[str, ...] = ()
    write: bool = False  # tạo phiếu pending_approval
    # đổi tham số của action sang tham số của tool
    map_inputs: Callable[[dict[str, Any]], dict[str, Any]] = field(default=lambda d: d)
    summarize: Callable[[dict[str, Any]], str] = field(default=lambda out: "Đã xong.")

    @property
    def department(self) -> str:
        return self.name.split(".", 1)[0]

    @property
    def action(self) -> str:
        return self.name.split(".", 1)[1]


def _pick(d: dict[str, Any], **renames: str) -> dict[str, Any]:
    """Giữ các khoá trong `renames` (khoá cũ → khoá mới), bỏ giá trị rỗng."""
    return {new: d[old] for old, new in renames.items() if d.get(old) not in (None, "")}


def _stock_summary(out: dict[str, Any]) -> str:
    items = out.get("items") or ([out] if out.get("sku") else [])
    if not items:
        return "Không có dữ liệu tồn kho."
    it = items[0]
    name = it.get("name") or it.get("sku")
    stocks = it.get("stocks") or []
    if stocks and "quantity" not in it:  # get_stock trả tồn theo từng chi nhánh trong `stocks`
        if len(stocks) == 1:
            return f"Tồn {name} tại {stocks[0].get('branch', '')}: {stocks[0].get('quantity')} {it.get('unit', '')}."
        return f"Tồn {name}: {it.get('total_quantity')} {it.get('unit', '')} ở {len(stocks)} chi nhánh."
    if "quantity" not in it:
        return f"Không có tồn kho của {name} tại chi nhánh này."
    return f"Tồn {name} tại {it.get('branch', '')}: {it.get('quantity')} {it.get('unit', '')}."


def _below_summary(out: dict[str, Any]) -> str:
    items = out.get("items") or []
    return f"{len(items)} mặt hàng dưới mức tối thiểu." if items else "Không có mặt hàng nào dưới mức tối thiểu."


def _approvals_summary(out: dict[str, Any]) -> str:
    items = out.get("items") or []
    return f"Có {len(items)} đơn/phiếu trong hàng đợi phê duyệt." if items else "Hiện không có đơn/phiếu nào cần duyệt."


_LEAVE_FIELD_LABELS = {
    "date_from": "ngày bắt đầu",
    "date_to": "ngày kết thúc",
    "leave_type": "loại phép",
    "session": "buổi nghỉ",
    "shift_schedule": "lịch ca",
}


def _leave_summary(out: dict[str, Any]) -> str:
    rec = out.get("recommendation")
    reasons = out.get("reasons") or []
    if rec == "needs_info":
        labels = [_LEAVE_FIELD_LABELS[field] for field in out.get("missing_info", []) if field in _LEAVE_FIELD_LABELS]
        detail = [reason for reason in reasons if not reason.startswith("Cần làm rõ:")]
        if labels:
            detail.insert(0, "Cần bổ sung " + ", ".join(labels) + ".")
        return " ".join(["Đơn chưa gửi.", *detail])
    reasons = " ".join(reasons)
    if rec == "recommend_reject":
        return ("Đơn chưa gửi: không đủ điều kiện. " + reasons).strip()
    return "Đã gửi đơn nghỉ phép, chờ quản lý duyệt."


_TRANSFER_STATUS = {
    "pending_approval": "chờ duyệt",
    "approved": "đã duyệt",
    "rejected": "bị từ chối",
    "ready": "sẵn sàng bàn giao",
    "handed_over": "đã giao cho tài xế",
    "in_transit": "đang vận chuyển",
    "delivered": "đã tới nơi, chờ nhận",
    "received": "đã nhận",
}


def _transfers_summary(out: dict[str, Any]) -> str:
    """Liệt kê từng yêu cầu: mặt hàng, số lượng, nơi nhận, trạng thái (tài xế cần biết giao gì)."""
    items = out.get("items") or []
    if not items:
        return "Không có yêu cầu chuyển hàng nào."
    lines = [
        f"• {it.get('item_name') or it.get('sku')}: {it.get('quantity')} {it.get('item_unit') or ''}".rstrip()
        + f" → {it.get('branch')} ({_TRANSFER_STATUS.get(str(it.get('status')), str(it.get('status')))})"
        for it in items[:10]
    ]
    more = f"\n… và {len(items) - 10} yêu cầu khác." if len(items) > 10 else ""
    return f"Có {out.get('count', len(items))} yêu cầu chuyển hàng:\n" + "\n".join(lines) + more


_SPECS = [
    ActionSpec(
        "ops.get_stock",
        "inventory",
        "get_stock",
        required=("sku",),
        map_inputs=lambda d: _pick(d, sku="sku", branch="branch"),
        summarize=_stock_summary,
    ),
    ActionSpec(
        "ops.list_stock",
        "inventory",
        "list_stock",
        map_inputs=lambda d: _pick(d, branch="branch", query="query", category="category", below_min="below_min"),
        summarize=lambda out: f"Có {len(out.get('items') or [])} mặt hàng trong kho.",
    ),
    ActionSpec(
        "ops.list_below_min",
        "inventory",
        "list_below_min",
        map_inputs=lambda d: _pick(d, branch="branch"),
        summarize=_below_summary,
    ),
    ActionSpec(
        "ops.list_stock_transfers",
        "inventory",
        "list_stock_transfers",
        map_inputs=lambda d: {},
        summarize=lambda out: _transfers_summary(out),
    ),
    ActionSpec(
        "ops.create_stock_request",
        "inventory",
        "create_stock_request",
        required=("sku", "qty"),
        write=True,
        map_inputs=lambda d: _pick(d, sku="sku", branch="branch", qty="quantity"),
        summarize=lambda out: f"Đã tạo yêu cầu chuyển hàng {out.get('request_id', '')}, chờ duyệt.",
    ),
    ActionSpec(
        "ops.list_approvals",
        "approvals",
        "list_approvals",
        map_inputs=lambda d: _pick(d, status="status", kind="kind"),
        summarize=_approvals_summary,
    ),
    ActionSpec(
        "finance.lookup_invoice",
        "ledger",
        "find_invoice",
        required=("supplier_id", "invoice_no"),
        map_inputs=lambda d: _pick(d, supplier_id="supplier_tax_code", invoice_no="invoice_no"),
        summarize=lambda out: "Đã tìm thấy hoá đơn." if out else "Không tìm thấy hoá đơn.",
    ),
    ActionSpec(
        "finance.get_supplier_info",
        "ledger",
        "get_supplier",
        required=("supplier_id",),
        map_inputs=lambda d: _pick(d, supplier_id="tax_code"),
        summarize=lambda out: f"Nhà cung cấp {out.get('name', '')}.".replace(" .", "."),
    ),
    ActionSpec(
        "finance.prepare_payment",
        "ledger",
        "create_payment_request",
        required=("supplier_id", "amount"),
        write=True,
        map_inputs=lambda d: {
            **_pick(d, supplier_id="supplier_tax_code", amount="amount", ref="po_no"),
            "reason": str(d.get("reason") or d.get("ref") or "Đề nghị thanh toán"),
        },
        summarize=lambda out: f"Đã lập đề nghị thanh toán {out.get('request_id', '')}, chờ duyệt.",
    ),
    ActionSpec(
        "finance.reconcile_invoice",
        "finance",
        "run",
        required=("file",),
        map_inputs=lambda d: _pick(d, file="file_path", po_no="po_no", receipt_no="receipt_no"),
        summarize=lambda out: "Đã đối chiếu hoá đơn.",
    ),
    ActionSpec(
        "sales.get_sales_summary",
        "crm",
        "get_sales_summary",
        required=("date_from", "date_to"),
        map_inputs=lambda d: _pick(d, date_from="date_from", date_to="date_to", branch="branch"),
        summarize=lambda out: "Đã tổng hợp doanh thu.",
    ),
    ActionSpec(
        "sales.preview_quote",
        "sales",
        "preview",
        required=("customer_id", "items"),
        map_inputs=lambda d: _pick(d, customer_id="customer_id", items="items", discount="discount"),
        summarize=lambda out: f"Tổng dự kiến {out['total']:,} VND.",
    ),
    ActionSpec(
        "sales.search_customer",
        "crm",
        "search_customer",
        required=("query",),
        map_inputs=lambda d: _pick(d, query="query"),
        summarize=lambda out: f"Tìm thấy {len(out.get('customers') or [])} khách hàng.",
    ),
    ActionSpec(
        "hr.review_leave",
        "hr",
        "review",
        required=("reason", "date_from", "date_to", "leave_type", "session"),
        write=True,
        map_inputs=lambda d: _pick(
            d,
            reason="message",
            date_from="date_from",
            date_to="date_to",
            leave_type="leave_type",
            session="session",
        ),
        summarize=_leave_summary,
    ),
    ActionSpec(
        "hr.review_attendance",
        "hr",
        "attendance",
        required=("date_from", "date_to"),
        map_inputs=lambda d: _pick(d, branch="branch", date_from="date_from", date_to="date_to"),
        summarize=lambda out: f"Phát hiện {len(out.get('anomalies') or [])} bất thường chấm công.",
    ),
    ActionSpec(
        "hr.get_leave_balance",
        "hr",
        "get_leave_balance",
        map_inputs=lambda d: _pick(d, employee_id="employee_id", year="year"),
        summarize=lambda out: "Đã lấy số ngày phép.",
    ),
    ActionSpec(
        "hr.get_shift_schedule",
        "hr",
        "get_shift_schedule",
        required=("date_from", "date_to"),
        map_inputs=lambda d: _pick(d, branch="branch", date_from="date_from", date_to="date_to"),
        summarize=lambda out: "Đã lấy lịch ca.",
    ),
    ActionSpec(
        "hr.list_employees",
        "hr",
        "list_employees",
        map_inputs=lambda d: _pick(d, branch="branch"),
        summarize=lambda out: f"{len(out.get('employees') or [])} nhân viên.",
    ),
    ActionSpec(
        "hr.create_employee",
        "hr",
        "create_employee",
        required=("name", "department", "role", "branch"),
        # Ghi thẳng (không qua phiếu duyệt): chỉ quản lý nhân sự / giám đốc, không liên quan tiền.
        map_inputs=lambda d: _pick(
            d, name="full_name", department="department", role="role", branch="branch", joined_date="joined_date"
        ),
        summarize=lambda out: f"Đã tạo hồ sơ {out.get('name', '')} ({out.get('employee_id', '')}).",
    ),
    ActionSpec(
        "cs.triage_inbox",
        "cs",
        "triage_inbox",
        map_inputs=lambda d: _pick(d, email_id="email_id", message="message"),
        summarize=lambda out: str(out.get("summary") or "Đã phân loại hộp thư CSKH."),
    ),
    ActionSpec(
        "cs.handle_email",
        "cs",
        "handle_email",
        required=("message",),
        map_inputs=lambda d: _pick(
            d,
            message="message",
            subject="subject",
            sender_email="sender_email",
            customer_id="customer_id",
            branch="branch",
            case_id="case_id",
        ),
        summarize=lambda out: str(out.get("summary") or "Đã soạn nháp phản hồi CSKH."),
    ),
    ActionSpec(
        "cs.reply_followup",
        "cs",
        "reply_followup",
        required=("case_id", "message"),
        map_inputs=lambda d: _pick(d, case_id="case_id", message="message"),
        summarize=lambda out: str(out.get("summary") or "Đã cập nhật lượt phản hồi CSKH."),
    ),
    ActionSpec(
        "cs.review_case",
        "cs",
        "review_case",
        map_inputs=lambda d: _pick(d, case_id="case_id"),
        summarize=lambda out: str(out.get("summary") or f"Có {len(out.get('cases') or [])} case CSKH."),
    ),
]

REGISTRY: dict[str, ActionSpec] = {s.name: s for s in _SPECS}
