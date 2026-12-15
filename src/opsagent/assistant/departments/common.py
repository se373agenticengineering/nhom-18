"""Phần dùng chung cho handler phòng ban."""

from __future__ import annotations

import uuid
from typing import Any

from opsagent.core.schemas import ErrorInfo, Subtask, SubtaskResult
from opsagent.graph.dispatch import current_run_id


def handler_run_id(prefix: str, subtask_id: str, *, unique_per_subtask: bool = False) -> str:
    """Trả `run_id` gắn với phiên cha từ `dispatch` (hoặc sinh mới duy nhất nếu chạy độc lập)."""
    parent = current_run_id()
    if parent:
        return f"{parent}_{subtask_id}" if unique_per_subtask else parent
    return f"{prefix}_{subtask_id}_{uuid.uuid4().hex[:8]}"


def tool_failure(subtask: Subtask, department: str, error: dict[str, Any], fallback: str) -> SubtaskResult:
    """Đổi `{"error": ErrorInfo}` của tool MCP thành subtask `failed`; `fallback` dùng khi lỗi không có thông điệp."""
    return SubtaskResult(
        subtask_id=subtask.id,
        department=department,
        status="failed",
        summary=error.get("message", fallback),
        error=ErrorInfo(**error),
    )
