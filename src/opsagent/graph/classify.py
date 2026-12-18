"""Node `classify` của UC-01: biến tin nhắn tự do thành `OpsRequest` bằng structured output.

Mỗi lần gọi là một lượt model; graph điều khiển vòng tự sửa. Lý do: docs/design-notes.md "Định tuyến yêu cầu".
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import get_args

from opsagent.core import prompts
from opsagent.core.llm import BaseLLMClient
from opsagent.core.prompts import DRAFT_MARKER, load_prompt, sanitize_text
from opsagent.core.schemas import Branch, ErrorInfo, Identity, Message, OpsRequest, Subtask, Usage, now_vn
from opsagent.core.structured import generate_structured
from opsagent.graph.catalog import Catalog, render_catalog, render_field_metadata

# Mỗi khoá phải có nhãn trong router.MISSING_LABELS.
MISSING_KEYS = (
    "supplier",
    "quantity",
    "branch",
    "sku",
    "date_range",
    "date",
    "employee",
    "amount",
    "incident",
    "report_type",
    "invoice",
    "customer",
)

# Đánh dấu ngữ cảnh có bản nháp đang mở; `demo_agent` chèn và router/classify nhận ra bằng cùng hằng số này.
ACTIVE_DRAFT_MARKER = f"{DRAFT_MARKER} (canonical, user-owned data)."


def current_date() -> date:
    """`OPSAGENT_TODAY` (ngày của dữ liệu giả lập) nếu có, không thì hôm nay giờ Việt Nam."""
    fixed = os.getenv("OPSAGENT_TODAY", "").strip()
    return date.fromisoformat(fixed) if fixed else now_vn().date()


def current_time() -> datetime:
    """Giờ Việt Nam hiện tại, trong ngày `current_date()`."""
    return datetime.combine(current_date(), now_vn().timetz())


@dataclass
class ClassifyOutcome:
    request: OpsRequest | None
    error: str | None  # thông điệp lỗi parse/schema để đưa vào lượt sửa
    llm_error: ErrorInfo | None  # lỗi gọi LLM (timeout, mạng): không tự sửa được
    usage: Usage


def _sanitize_context_text(text: str) -> str:
    """Gỡ thẻ dành riêng của server (`untrusted_data`, `session_context`, ...) khỏi văn bản không tin cậy."""
    return sanitize_text(text)


def router_system_prompt(catalog: Catalog) -> str:
    """Prompt hệ thống chung của router (`agents/orchestrator/router.md`): không chứa dữ liệu người dùng hay ngày giờ,
    nên mọi người dùng cùng một catalog đều nhận đúng cùng từng byte và dùng chung prompt cache."""
    return (
        load_prompt("orchestrator", "router.md")
        .replace("{catalog}", render_catalog(catalog))
        .replace("{field_metadata}", render_field_metadata(catalog))
        .replace("{branches}", ", ".join(get_args(Branch)))
        .replace("{missing_keys}", ", ".join(MISSING_KEYS))
    )


def build_messages(
    message: str,
    identity: Identity,
    catalog: Catalog,
    feedback: list[str],
    history: list[dict[str, str]] | None = None,
    context_summary: str = "",
) -> list[Message]:
    """Thứ tự: prompt chung, khối ngữ cảnh người dùng (tin riêng), tóm tắt, lịch sử từng lượt, tin mới.

    Xem `core/prompts.py`. Người dùng, vai trò, chi nhánh và ngày nằm ở khối ngữ cảnh, không nằm trong prompt chung.
    """
    return prompts.build_messages(
        router_system_prompt(catalog),
        identity,
        current_date(),
        message,
        summary=context_summary,
        history=history,
        feedback=feedback,
    )


def is_personal_week_summary(message: str) -> bool:
    """Nhận diện câu gợi ý trên Web và câu tương đương trên Telegram."""
    normalized = unicodedata.normalize("NFC", message).casefold().strip().rstrip("?!.")
    return " ".join(normalized.split()) in {"tóm tắt việc của tôi tuần này", "tom tat viec cua toi tuan nay"}


def _personal_week_summary(identity: Identity) -> OpsRequest:
    today = current_date()
    monday = today - timedelta(days=today.weekday())
    return OpsRequest(
        intent="personal_week_summary",
        departments=["hr", "ops"],
        route="multi",
        subtasks=[
            Subtask(
                id="t1",
                department="hr",
                action="get_shift_schedule",
                inputs={
                    "branch": identity.branch,
                    "employee_id": identity.user_id,
                    "date_from": monday.isoformat(),
                    "date_to": (monday + timedelta(days=6)).isoformat(),
                },
            ),
            Subtask(id="t2", department="ops", action="list_approvals", inputs={"scope": "assigned"}),
        ],
    )


def classify(
    llm: BaseLLMClient,
    message: str,
    identity: Identity,
    catalog: Catalog,
    feedback: list[str],
    *,
    history: list[dict[str, str]] | None = None,
    context_summary: str = "",
) -> ClassifyOutcome:
    if is_personal_week_summary(message):
        return ClassifyOutcome(request=_personal_week_summary(identity), error=None, llm_error=None, usage=Usage())

    res = generate_structured(
        llm,
        build_messages(message, identity, catalog, feedback, history=history, context_summary=context_summary),
        OpsRequest,
        max_retries=0,
        channel=identity.channel,
        raise_unanswered=True,
    )
    if res.is_valid:
        return ClassifyOutcome(request=res.data, error=None, llm_error=None, usage=res.total_usage)
    err = res.error
    if err is not None and err.code != "validation_failed":
        return ClassifyOutcome(request=None, error=None, llm_error=err, usage=res.total_usage)
    return ClassifyOutcome(
        request=None,
        error=err.message if err else "output is not a valid OpsRequest",
        llm_error=None,
        usage=res.total_usage,
    )
