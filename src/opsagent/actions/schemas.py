"""Kiểu dữ liệu vào/ra của lớp action."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from opsagent.core.schemas import ErrorInfo

Via = Literal["manual", "assistant", "schedule"]
ActionStatus = Literal["done", "waiting_approval", "failed"]
# Kết cục ghi dữ liệu khi action lỗi: `not_written` = chắc chắn chưa ghi gì (chặn trước khi gọi tool);
# `unknown` = đã gọi tool nhưng không biết có ghi hay chưa (ngoại lệ giữa chừng, timeout, tool báo lỗi).
WriteOutcome = Literal["not_written", "unknown"]


class ActionResult(BaseModel):
    """Kết quả một action; cùng trường với `SubtaskResult` để web và orchestrator đọc chung."""

    action: str
    status: ActionStatus
    summary: str
    output: dict[str, Any] = Field(default_factory=dict)
    approval_id: str | None = None
    error: ErrorInfo | None = None
    run_id: str
    via: Via = "manual"
    field: str | None = None  # tham số sai khi lỗi validation_failed
    outcome: WriteOutcome | None = None  # chỉ đặt khi status == "failed"
