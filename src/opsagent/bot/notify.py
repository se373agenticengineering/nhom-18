"""Tiện ích hiển thị thẻ phê duyệt và nút Duyệt / Từ chối inline (#65, contracts §5)."""

from __future__ import annotations

from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

TELEGRAM_MAX_TEXT = 4096

CALLBACK_PREFIX = "apr"
DECISION_CODES = {"approved": "a", "rejected": "r"}
CODE_TO_DECISION = {"a": "approved", "r": "rejected"}

KIND_LABELS = {
    "leave_request": "Đơn nghỉ phép",
    "payment_request": "Lệnh chi thanh toán",
    "scheduled_job": "Lịch báo cáo tần suất cao",
    "supplier_bank_change": "Thay đổi tài khoản NCC",
}


def build_approval_keyboard(approval_id: str) -> InlineKeyboardMarkup:
    """Tạo bàn phím inline Duyệt / Từ chối; kiểm giới hạn 64 byte của Telegram callback_data."""
    approve_data = f"{CALLBACK_PREFIX}:{DECISION_CODES['approved']}:{approval_id}"
    reject_data = f"{CALLBACK_PREFIX}:{DECISION_CODES['rejected']}:{approval_id}"
    if len(approve_data.encode("utf-8")) > 64 or len(reject_data.encode("utf-8")) > 64:
        raise ValueError(f"approval_id quá dài cho Telegram callback_data: {approval_id!r}")
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Duyệt", callback_data=approve_data),
                InlineKeyboardButton("❌ Từ chối", callback_data=reject_data),
            ]
        ]
    )


def parse_approval_callback(data: str) -> tuple[str, str] | None:
    """Giải mã `apr:a:<approval_id>` hoặc `apr:r:<approval_id>` -> `(decision, approval_id)`."""
    parts = (data or "").split(":", 2)
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX:
        return None
    decision = CODE_TO_DECISION.get(parts[1])
    approval_id = parts[2].strip()
    if decision is None or not approval_id:
        return None
    return decision, approval_id


def format_approval_text(approval: dict[str, Any]) -> str:
    """Định dạng nội dung tiếng Việt cho `ApprovalRequest` hiển thị trong chat."""
    kind = approval.get("kind", "leave_request")
    kind_label = KIND_LABELS.get(kind, kind)
    payload = approval.get("payload") or {}
    lines = [
        f"📋 *{kind_label}*",
        f"• Tiêu đề: {approval.get('title', 'Yêu cầu phê duyệt')}",
        f"• Mã duyệt: `{approval['approval_id']}`",
        f"• Người đề xuất: `{approval.get('requested_by', '')}`",
        f"• Người duyệt chỉ định: `{approval.get('approver_user_id', '')}`",
        f"• Trạng thái: `{approval.get('status', 'pending_approval')}`",
    ]
    if kind == "payment_request":
        amount = payload.get("amount")
        if isinstance(amount, int):
            lines.append(f"• Số tiền: {amount:,}đ".replace(",", "."))
        if payload.get("supplier_name"):
            lines.append(f"• Nhà cung cấp: {payload['supplier_name']}")
        if payload.get("po_no"):
            lines.append(f"• Số PO: {payload['po_no']}")
        if payload.get("reason"):
            lines.append(f"• Lý do: {payload['reason']}")
    elif kind == "leave_request":
        if payload.get("employee_name"):
            lines.append(f"• Nhân viên: {payload['employee_name']}")
        if payload.get("date_from") and payload.get("date_to"):
            lines.append(f"• Thời gian: {payload['date_from']} → {payload['date_to']}")
        if payload.get("requested_days") is not None:
            lines.append(f"• Số ngày: {payload['requested_days']}")
        if payload.get("reason"):
            lines.append(f"• Lý do: {payload['reason']}")
    return "\n".join(lines)


def split_telegram_text(text: str, limit: int = TELEGRAM_MAX_TEXT) -> list[str]:
    """Chia văn bản dài quá giới hạn 4096 ký tự của Telegram theo ranh giới dòng."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit + 1)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    return chunks
