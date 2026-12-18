"""Schema riêng cho UC-11: CSKH xử lý hộp thư khách hàng nhiều lượt (docs/uc/UC-11.md §4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

EmailCategory = Literal["complaint", "inquiry", "wholesale", "refund_exchange", "spam"]
SeverityLevel = Literal["high", "medium", "low", "none"]
CaseStatus = Literal[
    "open",
    "waiting_customer",
    "waiting_department",
    "resolved",
    "flagged_injection",
    "closed_spam",
]


class EmailMessage(BaseModel):
    """Một thư đến từ hộp thư thử nghiệm hoặc luồng hội thoại tiếp nối của khách hàng."""

    model_config = ConfigDict(extra="forbid")

    email_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    sender_email: str = Field(min_length=1)
    sender_name: str = ""
    subject: str = ""
    body: str = Field(min_length=1)
    received_at: str = Field(min_length=1)
    branch_hint: str | None = None
    customer_id: str | None = None


class ClassificationResult(BaseModel):
    """Kết quả phân loại email 5 nhãn và cờ kiểm tra an toàn."""

    model_config = ConfigDict(extra="forbid")

    category: EmailCategory
    confidence: float = Field(ge=0.0, le=1.0, default=0.9)
    severity: SeverityLevel = "medium"
    summary: str = ""
    injection_detected: bool = False
    security_flags: list[str] = Field(default_factory=list)
    reason: str = ""


class CommitmentItem(BaseModel):
    """Một cam kết cụ thể với khách hàng, bắt buộc gắn mã danh mục và trích dẫn KB."""

    model_config = ConfigDict(extra="forbid")

    commitment_id: str
    code: str
    description: str
    policy_ref: str
    turn_no: int = Field(ge=1)
    created_at: str
    status: Literal["active", "fulfilled", "needs_approval", "voided"] = "active"


class DepartmentHandoff(BaseModel):
    """Phiếu chuyển việc từ `cs` sang phòng ban liên quan qua Orchestrator."""

    model_config = ConfigDict(extra="forbid")

    handoff_id: str
    target_department: Literal["sales", "ops"]
    action: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    reason: str
    status: Literal["pending_dispatch", "dispatched", "done", "failed", "skipped"] = "pending_dispatch"
    subtask_summary: str = ""
    created_at: str


class DraftValidationResult(BaseModel):
    """Kết quả kiểm chứng bản nháp phản hồi với KB trích dẫn và danh mục cam kết."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    violations: list[str] = Field(default_factory=list)
    missing_citations: list[str] = Field(default_factory=list)
    unknown_citations: list[str] = Field(default_factory=list)
    suggested_fix: str = ""


class ReplyDraft(BaseModel):
    """Bản nháp phản hồi khách hàng (luôn ở trạng thái `draft` hoặc `blocked`, không tự gửi mail)."""

    model_config = ConfigDict(extra="forbid")

    subject: str
    body: str
    citations: list[str] = Field(default_factory=list)
    commitments: list[CommitmentItem] = Field(default_factory=list)
    needs_approval: bool = False
    status: Literal["draft", "blocked"] = "draft"
    validation: DraftValidationResult


class CSTurnRecord(BaseModel):
    """Một lượt hội thoại đã lưu trong lịch sử case."""

    model_config = ConfigDict(extra="forbid")

    turn_no: int = Field(ge=1)
    direction: Literal["inbound", "outbound_draft", "outbound_sent", "system"]
    timestamp: str
    actor: str
    summary: str
    content: str
    commitments_added: list[str] = Field(default_factory=list)
    handoff_departments: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    security_flags: list[str] = Field(default_factory=list)


class CSCaseState(BaseModel):
    """Trạng thái bền vững của một case CSKH nhiều lượt."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    thread_id: str
    customer: dict[str, Any] = Field(default_factory=dict)
    category: EmailCategory
    severity: SeverityLevel = "medium"
    status: CaseStatus = "open"
    commitments: list[CommitmentItem] = Field(default_factory=list)
    handoffs: list[DepartmentHandoff] = Field(default_factory=list)
    response_deadline: str
    history: list[CSTurnRecord] = Field(default_factory=list)
    compaction_count: int = 0
    compaction_checkpoint: str = ""
    security_flags: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str


class CSProcessResult(BaseModel):
    """Kết quả một lượt xử lý email/phản hồi của `CSWorkflow`."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    case_id: str
    thread_id: str
    turn_no: int
    classification: ClassificationResult
    injection_blocked: bool = False
    crm_customer: dict[str, Any] | None = None
    policy_hits: list[dict[str, Any]] = Field(default_factory=list)
    draft: ReplyDraft
    handoffs: list[DepartmentHandoff] = Field(default_factory=list)
    prior_commitments_recalled: list[str] = Field(default_factory=list)
    response_deadline: str
    compacted: bool = False
    compaction_event: dict[str, Any] | None = None
    case_status: CaseStatus
    trace_path: str | None = None
