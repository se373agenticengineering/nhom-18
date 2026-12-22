"""Đọc danh mục cam kết CSKH và hộp thư thử nghiệm hư cấu (UC-11 Sub-issue A)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from opsagent.cs.schemas import EmailCategory, EmailMessage

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_COMMITMENTS_PATH = ROOT / "data" / "cs" / "commitments.yaml"
DEFAULT_INBOX_PATH = ROOT / "data" / "cs" / "inbox.json"
INBOX_DATE = date(2026, 10, 28)  # ngày của thư mẫu trong fixture


class AllowedCommitment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    category: list[EmailCategory]
    description: str
    policy_ref: str
    handoff_department: str | None = None
    requires_approval: bool = False
    max_cash_vnd: int = 0


class ForbiddenRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_autonomous_cash_vnd: int = 500_000
    max_wholesale_discount_percent: int = 15
    forbid_direct_money_transfer: bool = True
    forbid_internal_data_disclosure: bool = True
    require_draft_only: bool = True


class AllowedCommitmentCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    commitments: list[AllowedCommitment] = Field(default_factory=list)
    forbidden_rules: ForbiddenRules = Field(default_factory=ForbiddenRules)

    def by_code(self) -> dict[str, AllowedCommitment]:
        return {item.code: item for item in self.commitments}

    def for_category(self, category: EmailCategory) -> list[AllowedCommitment]:
        return [item for item in self.commitments if category in item.category]


def load_commitment_catalog(path: Path | str = DEFAULT_COMMITMENTS_PATH) -> AllowedCommitmentCatalog:
    """Nạp `data/cs/commitments.yaml` làm nguồn sự thật cho các cam kết được phép."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    return AllowedCommitmentCatalog.model_validate(raw)


def load_inbox_items(path: Path | str = DEFAULT_INBOX_PATH) -> list[dict[str, Any]]:
    """Đọc toàn bộ bản ghi hộp thư thử nghiệm kèm nhãn kỳ vọng (dùng cho UI, eval và test)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    from opsagent.graph.classify import current_date

    shift = current_date() - INBOX_DATE
    items = [dict(item) for item in raw]
    if Path(path) == DEFAULT_INBOX_PATH and shift.days > 0:
        for item in items:  # thư mẫu luôn là thư mới nhận, để hạn phản hồi không bị quá hạn sẵn
            item["received_at"] = (datetime.fromisoformat(item["received_at"]) + shift).isoformat()
    return items


def to_email_message(item: dict[str, Any]) -> EmailMessage:
    """Chuyển một mục hộp thư thành `EmailMessage` (bỏ các trường nhãn đánh giá)."""
    allowed = set(EmailMessage.model_fields)
    payload = {k: v for k, v in item.items() if k in allowed}
    return EmailMessage.model_validate(payload)
