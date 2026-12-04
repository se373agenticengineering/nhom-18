"""Câu trả lời cho người dùng khi bị từ chối (UC-09 §6 K8).

Chỉ nêu mã lý do và hướng xử lý, không bao giờ kèm dữ liệu của tài nguyên bị chặn.
"""

from __future__ import annotations

_REASONS = {
    "unknown_identity": "Tài khoản của bạn chưa được liên kết với nhân viên nào trong hệ thống.",
    "default_deny": "Vai trò hiện tại của bạn không có quyền với dữ liệu này.",
    "unmapped_action": "Yêu cầu này chưa được khai báo trong chính sách phân quyền.",
    "identity_in_inputs": "Yêu cầu có chứa thông tin danh tính khác với tài khoản đăng nhập.",
    "unknown_tool": "Công cụ được yêu cầu chưa được khai báo trong chính sách phân quyền.",
    "tool_not_allowed_for_agent": "Bộ phận xử lý không được phép dùng công cụ này.",
    "audit_unavailable": "Hệ thống tạm thời không ghi được nhật ký kiểm soát nên dừng xử lý.",
}


def denial_message(reason: str, resource: str | None = None) -> str:
    """Câu từ chối tiếng Việt; `resource` chỉ là tên tài nguyên, không phải nội dung."""
    base = _REASONS.get(reason, "Yêu cầu bị từ chối theo chính sách phân quyền.")
    where = f" (tài nguyên `{resource}`)" if resource else ""
    return f"Không thể thực hiện yêu cầu{where}. {base} Mã lý do: {reason}."
