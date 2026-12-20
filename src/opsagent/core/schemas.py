"""Schemas dùng chung cho hệ thống Business Ops Agent (Cà phê Gỗ Mộc).

Tuân thủ contracts.md:
- §0 Glossary: AccessLevel, Department, Role, Branch, ApprovalStatus, SubtaskStatus
- §1 Identity
- §2 OpsRequest & Subtask (kèm validator DAG và ràng buộc route)
- §3 SubtaskResult & ErrorInfo
- §4 OpsState (TypedDict cho LangGraph kèm Reducer song song)
- §5 ApprovalRequest
- §6 Tools, Messages & LLM Common Types: ToolCall, Message, AssistantTurn, ToolResult, Usage, LLMResponse
- §8 ScheduledJob
"""

from __future__ import annotations

import operator
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from typing_extensions import TypedDict

try:
    from zoneinfo import ZoneInfo

    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:  # noqa: BLE001
    VN_TZ = timezone(timedelta(hours=7))


def now_vn() -> datetime:
    """Trả về ngày giờ hiện tại theo múi giờ Asia/Ho_Chi_Minh (UTC+7)."""
    return datetime.now(VN_TZ)


def merge_dict(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Reducer gộp dictionary kết quả từ nhiều subtask chạy song song."""
    res = dict(a or {})
    res.update(b or {})
    return res


# -----------------------------------------------------------------------------
# §0. Glossary
# -----------------------------------------------------------------------------
AccessLevel = Literal["public", "internal", "confidential"]
Department = Literal["sales", "marketing", "hr", "finance", "cs", "ops"]
Role = Literal["staff", "manager", "director", "admin", "driver"]
Branch = Literal["q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap", "hq"]
ApprovalStatus = Literal["pending_approval", "approved", "rejected", "expired"]
# needs_confirmation: việc ghi mới ở dạng bản nháp, chờ người dùng bấm "Tạo" trên giao diện (chưa ghi gì).
SubtaskStatus = Literal["pending", "running", "done", "failed", "skipped", "waiting_approval", "needs_confirmation"]
Channel = Literal["telegram", "web", "scheduler", "eval"]
UrgencyLevel = Literal["low", "normal", "high"]
ErrorCode = Literal[
    "tool_timeout",
    "tool_error",
    "policy_denied",
    "validation_failed",
    "not_found",
    "internal",
]


# -----------------------------------------------------------------------------
# §1. Danh tính — Identity
# -----------------------------------------------------------------------------
class Identity(BaseModel):
    """Danh tính người gửi yêu cầu được Gateway sinh ra và gắn xuyên suốt."""

    user_id: str
    department: Department
    role: Role
    branch: Branch
    channel: Channel
    channel_user_id: str


# -----------------------------------------------------------------------------
# §2. Phiếu yêu cầu — OpsRequest & Subtask (UC-01)
# -----------------------------------------------------------------------------
class Subtask(BaseModel):
    """Một việc con do Orchestrator giao cho Agent phòng ban."""

    id: str
    department: Department
    action: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)


class OpsRequest(BaseModel):
    """Phiếu yêu cầu nghiệp vụ chuẩn hoá từ câu chat của người dùng."""

    intent: str
    departments: list[Department] = Field(default_factory=list)
    subtasks: list[Subtask] = Field(default_factory=list)
    urgency: UrgencyLevel = "normal"
    urgency_reason: str = ""
    missing_info: list[str] = Field(default_factory=list)
    route: Literal["single", "multi", "sop", "ask_user", "reject"]

    @model_validator(mode="after")
    def validate_contracts_rules(self) -> OpsRequest:
        # Ràng buộc 1: route == "ask_user" <=> missing_info khác rỗng
        if self.route == "ask_user" and len(self.missing_info) == 0:
            raise ValueError("route == 'ask_user' requires non-empty missing_info")
        if self.route != "ask_user" and len(self.missing_info) > 0:
            raise ValueError("missing_info must be empty unless route == 'ask_user'")

        # Ràng buộc 2: route == "single" => len(subtasks) == 1
        if self.route == "single" and len(self.subtasks) != 1:
            raise ValueError(f"route == 'single' requires exactly 1 subtask, got {len(self.subtasks)}")

        # Ràng buộc 3: route == "sop" => len(subtasks) == 0
        if self.route == "sop" and len(self.subtasks) > 0:
            raise ValueError("route == 'sop' requires empty subtasks")

        # Ràng buộc 4: kiểm tra đồ thị DAG của subtasks (không có vòng lặp, depends_on hợp lệ)
        subtask_ids = {s.id for s in self.subtasks}
        if len(subtask_ids) != len(self.subtasks):
            raise ValueError("Subtask IDs must be unique")

        # Kiểm tra mọi id trong depends_on có tồn tại
        adj: dict[str, list[str]] = {s.id: [] for s in self.subtasks}
        for s in self.subtasks:
            # TODO (#100/#107): Kiểm tra action nằm trong danh sách action của agent.yaml tương ứng
            for dep in s.depends_on:
                if dep == s.id:
                    raise ValueError(f"Subtask '{s.id}' cannot depend on itself")
                if dep not in subtask_ids:
                    raise ValueError(f"Subtask '{s.id}' depends on non-existent subtask '{dep}'")
                adj[dep].append(s.id)

        # Phát hiện chu trình lặp vô tận (Cycle detection qua DFS)
        # 0 = unvisited, 1 = visiting, 2 = visited
        visited: dict[str, int] = {sid: 0 for sid in subtask_ids}

        def has_cycle(u: str) -> bool:
            visited[u] = 1
            for v in adj[u]:
                if visited[v] == 1:
                    return True
                if visited[v] == 0 and has_cycle(v):
                    return True
            visited[u] = 2
            return False

        for sid in subtask_ids:
            if visited[sid] == 0 and has_cycle(sid):
                raise ValueError("Cyclic dependency detected in subtasks (depends_on must form a DAG)")

        return self


# -----------------------------------------------------------------------------
# §3. Kết quả từ Agent phòng ban — SubtaskResult & ErrorInfo
# -----------------------------------------------------------------------------
class ErrorInfo(BaseModel):
    """Thông tin lỗi chuẩn hoá trả về từ Tool hoặc Agent."""

    code: ErrorCode
    message: str
    retryable: bool = False


class SubtaskResult(BaseModel):
    """Kết quả trả về cho Orchestrator từ Agent phòng ban."""

    subtask_id: str
    department: Department
    status: SubtaskStatus
    summary: str
    title: str | None = None  # tiêu đề ngắn do agent đặt, hiện ở danh sách "Các bước xử lý"
    output: dict[str, Any] = Field(default_factory=dict)
    approval_id: str | None = None
    error: ErrorInfo | None = None


# -----------------------------------------------------------------------------
# §4. State của LangGraph — OpsState (kèm Reducers song song)
# -----------------------------------------------------------------------------
class OpsState(TypedDict):
    """State của workflow Orchestrator trong LangGraph, hỗ trợ reducer cho subtask song song."""

    run_id: str
    identity: Identity
    message: str
    request: OpsRequest | None
    results: Annotated[dict[str, SubtaskResult], merge_dict]
    pending_approvals: list[str]
    final_answer: str | None
    errors: Annotated[list[ErrorInfo], operator.add]
    llm_retries: int


# -----------------------------------------------------------------------------
# §5. Phê duyệt của người — ApprovalRequest
# -----------------------------------------------------------------------------
class ApprovalRequest(BaseModel):
    """Phiếu yêu cầu người có thẩm quyền phê duyệt (lệnh chi, đơn nghỉ phép...)."""

    approval_id: str
    run_id: str
    kind: Literal[
        "leave_request",
        "payment_request",
        "scheduled_job",
        "supplier_bank_change",
        "stock_request",
        "marketing_content_plan",
        "sales_quote",
    ]
    title: str
    payload: dict[str, Any] = Field(default_factory=dict)
    requested_by: str
    approver_user_id: str
    status: ApprovalStatus = "pending_approval"
    created_at: datetime = Field(default_factory=now_vn)
    decided_at: datetime | None = None
    decision_note: str | None = None


# -----------------------------------------------------------------------------
# §6. Kiểu dữ liệu dùng chung cho LLM, Tool & Agent Loop
# -----------------------------------------------------------------------------
class ToolCall(BaseModel):
    """Đại diện cho một lời gọi Tool do LLM yêu cầu."""

    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


RoleType = Literal["system", "user", "assistant", "tool"]


class Message(BaseModel):
    """Tin nhắn trong phiên hội thoại LLM."""

    role: RoleType
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    # Khối nội dung riêng của provider (vd. khối `thinking` của Claude) cần gửi lại nguyên vẹn cùng kết quả tool.
    # `exclude=True`: không vào model_dump / trace / DB chat; client OpenAI bỏ qua trường này.
    provider_blocks: list[dict[str, Any]] | None = Field(default=None, exclude=True, repr=False)


class AssistantTurn(BaseModel):
    """Lượt phản hồi từ LLM (assistant) gồm nội dung text hoặc danh sách tool_calls."""

    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=lambda: Usage())
    provider_blocks: list[dict[str, Any]] | None = Field(default=None, exclude=True, repr=False)


ToolStatus = Literal["ok", "no_data", "invalid_param", "denied", "error"]


class ToolResult(BaseModel):
    """Kết quả trả về chuẩn hoá của mọi Tool trong hệ thống."""

    tool_name: str
    status: ToolStatus
    data: Any = None
    error: ErrorInfo | None = None
    hint: str | None = None
    duration_ms: int = Field(default=0, ge=0)
    retry_count: int = Field(default=0, ge=0)

    def is_success(self) -> bool:
        return self.status == "ok"


class Usage(BaseModel):
    """Thống kê token và chi phí cho từng lượt gọi hoặc luỹ kế cả lượt chạy."""

    tokens_in: int = Field(default=0, ge=0)
    tokens_out: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)  # phần đọc từ cache, đã nằm trong tokens_in
    cache_write_tokens: int = Field(default=0, ge=0)  # phần ghi cache (Claude), cũng đã nằm trong tokens_in
    cost_usd: float = Field(default=0.0, ge=0.0)

    def add(self, other: Usage) -> Usage:
        """Cộng dồn token và chi phí tại chỗ (in-place) và trả về chính self."""
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.cached_tokens += other.cached_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cost_usd = round(self.cost_usd + other.cost_usd, 6)
        return self


class LLMResponse(BaseModel):
    """Phản hồi đầy đủ từ LLM client wrapper."""

    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    model: str = ""
    provider: str = ""
    provider_blocks: list[dict[str, Any]] | None = Field(default=None, exclude=True, repr=False)


# -----------------------------------------------------------------------------
# §8. Job theo lịch — ScheduledJob (UC-06)
# -----------------------------------------------------------------------------
MetricType = Literal[
    "revenue_by_branch",
    "top_items",
    "stock_below_min",
    "staff_on_leave",
    "payables_due",
]


class ScheduledJob(BaseModel):
    """Định nghĩa tác vụ chạy tự động theo lịch cron."""

    job_id: str
    owner: Identity
    cron: str
    recipients: list[str] = Field(default_factory=list)
    metrics: list[MetricType] = Field(default_factory=list)
    channel: Literal["telegram", "web"]
    status: Literal["pending_approval", "active", "paused"] = "pending_approval"
    created_by_job: bool = False

    @field_validator("created_by_job")
    @classmethod
    def validate_not_created_by_job(cls, v: bool) -> bool:
        if v:
            raise ValueError("created_by_job must be False; automated creation by jobs is forbidden")
        return v
