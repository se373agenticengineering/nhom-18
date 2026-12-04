"""Schema riêng của UC-06 phần tạo job (spec UC-06 §4).

`ScheduledJob`, `Identity`, `ApprovalRequest`, `ErrorInfo` lấy từ `core/schemas.py`, không định nghĩa lại.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from opsagent.core.schemas import ErrorInfo, MetricType, ScheduledJob

ROOT = Path(__file__).resolve().parents[3]
POLICY_PATH = ROOT / "config" / "policy.yaml"

ALL_METRICS: tuple[MetricType, ...] = (
    "revenue_by_branch",
    "top_items",
    "stock_below_min",
    "staff_on_leave",
    "payables_due",
)


class JobDraft(BaseModel):
    """Đầu ra `parse_request`, chưa được kiểm. Có `missing_info` thì không được lưu."""

    cron: str | None = None
    recipients: list[str] = Field(default_factory=list)
    metrics: list[MetricType] = Field(default_factory=list)
    channel: Literal["telegram", "web"] = "telegram"
    missing_info: list[str] = Field(default_factory=list)
    source_text: str = ""
    assumed: list[str] = Field(default_factory=list)  # giá trị mặc định phải nêu khi đọc lại, ví dụ "time"
    rejected_recipients: list[str] = Field(default_factory=list)  # người nhận ngoài công ty bị loại
    creates_job: bool = False  # câu yêu cầu đòi job tự tạo thêm job


class ScheduleLimits(BaseModel):
    """Giới hạn job, đọc từ phần `schedule` của `config/policy.yaml`."""

    max_jobs_per_user: int = Field(default=5, ge=1)
    approval_below_minutes: int = Field(default=60, ge=1)  # khoảng cách dưới ngưỡng này phải có người duyệt
    min_interval_minutes: int = Field(default=5, ge=1)  # dưới ngưỡng này bị từ chối cứng
    allow_job_created_by_job: Literal[False] = False  # contracts §8: luôn False

    @classmethod
    def load(cls, path: Path | str = POLICY_PATH) -> ScheduleLimits:
        p = Path(path)
        data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) if p.exists() else None
        return cls(**((data or {}).get("schedule") or {}))


Outcome = Literal["ask_user", "needs_confirmation", "saved", "pending_approval", "rejected"]


class ScheduleResult(BaseModel):
    """Kết quả của `schedule_job` / `confirm`; `message` là câu tiếng Việt cho người dùng đọc."""

    outcome: Outcome
    message: str
    job: ScheduledJob | None = None
    reason: str | None = None  # mã lý do khi `rejected`
    missing_info: list[str] = Field(default_factory=list)
    assumed: list[str] = Field(default_factory=list)
    rejected_recipients: list[str] = Field(default_factory=list)
    next_runs: list[datetime] = Field(default_factory=list)
    confirmation_id: str | None = None
    approval_id: str | None = None
    run_id: str | None = None


# ---- Luồng B: báo cáo mỗi kỳ (spec UC-06 §4) ----

MetricStatus = Literal["ok", "missing", "denied"]


class MetricSection(BaseModel):
    """Một nhóm số liệu đã chuẩn hoá. Bảng số trong báo cáo do code điền từ đây, LLM không chạm vào."""

    metric: MetricType
    status: MetricStatus
    data: dict[str, Any] = Field(default_factory=dict)  # tiền là int đồng; rỗng khi missing/denied
    source_query: str = ""  # JSON {"db", "sql", "params"}: validator chạy lại đúng truy vấn này trên SQLite
    error: ErrorInfo | None = None
    as_of: str = ""  # ngày của thời điểm lịch, ISO


class WeeklyReport(BaseModel):
    job_id: str
    period: str
    sections: list[MetricSection]  # theo thứ tự cố định của contracts §8, chỉ gồm nhóm job yêu cầu
    incomplete: list[str] = Field(default_factory=list)  # nhóm `missing` hoặc `denied`
    narrative: str | None = None  # None khi chỉ gửi bảng số (template_only hoặc không có nhận xét)
    validated: bool = False
