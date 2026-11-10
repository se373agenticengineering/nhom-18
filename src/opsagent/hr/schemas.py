"""UC-03 schemas; generic contract fields retain their shared names."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str
    department: str
    role: Literal["staff", "manager", "director", "admin"]
    branch: str
    channel: Literal["telegram", "web", "scheduler", "eval"] = "eval"
    channel_user_id: str = "local-eval"


class ErrorInfo(BaseModel):
    code: Literal[
        "tool_timeout",
        "tool_error",
        "policy_denied",
        "validation_failed",
        "not_found",
        "internal",
    ]
    message: str
    retryable: bool = False


class HRFailure(Exception):
    def __init__(self, code, message, retryable=False):
        super().__init__(message)
        self.info = ErrorInfo(code=code, message=message, retryable=retryable)


class LeaveRequest(BaseModel):
    request_id: str
    employee_id: str
    date_from: str | None = None
    date_to: str | None = None
    leave_type: Literal["annual", "unpaid"] | None = None
    session: Literal["full_day", "morning", "afternoon"] | None = None
    missing_info: list[str] = Field(default_factory=list)


class LeaveDecision(LeaveRequest):
    model_config = ConfigDict(extra="allow")
    recommendation: Literal["recommend_approve", "recommend_reject", "needs_info"]
    requested_days: str | None = None
    reasons: list[str] = Field(default_factory=list)
    reason_code: str = ""
    evidence_refs: list[str] = Field(default_factory=list)
    policy_version: str = ""
    context_version: str = ""


class LeaveUpdateResult(BaseModel):
    request_id: str
    approval_id: str
    applied: bool
    already_applied: bool
    record_id: str
