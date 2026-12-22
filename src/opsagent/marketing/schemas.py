"""Schema lịch nội dung Marketing theo giờ địa phương Việt Nam (UC-10)."""

from __future__ import annotations

from datetime import date, time
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MarketingChannel = Literal["facebook", "instagram"]
PlanMonth = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$", description="Requested month in YYYY-MM format."),
]


class ContentPlanRequest(BaseModel):
    """Tháng, kênh và yêu cầu nội dung cho một lần sinh lịch."""

    model_config = ConfigDict(extra="forbid")

    month: PlanMonth
    channels: list[MarketingChannel] = Field(min_length=1)
    brief: str = Field(default="", max_length=2000, description="Optional campaign or editorial brief.")

    @field_validator("month")
    @classmethod
    def _validate_calendar_month(cls, value: str) -> str:
        date.fromisoformat(f"{value}-01")
        return value


class PromotionClaim(BaseModel):
    """Một khẳng định về ưu đãi và nguồn hỗ trợ khẳng định đó."""

    model_config = ConfigDict(extra="forbid")

    promotion_id: NonBlank = Field(description="Promotion identifier from the knowledge base.")
    claim: NonBlank = Field(description="The promotion claim made in the post.")
    citation: str = Field(
        pattern=r"^\[[A-Za-z0-9][A-Za-z0-9-]* §[0-9]+\.[0-9]+\]$",
        description="Knowledge-base citation in the form [doc-id §1.1].",
    )


class ContentPost(BaseModel):
    """Một bài nháp gắn với một khung giờ và kênh đăng."""

    model_config = ConfigDict(extra="forbid")

    publish_date: date = Field(description="Local publication date in Vietnam.")
    publish_time: time = Field(description="Local publication time at minute precision, without an offset.")
    channel: MarketingChannel
    topic: NonBlank
    product_ids: list[NonBlank] = Field(min_length=1, description="Product identifiers from the catalog.")
    key_message: NonBlank
    cta: NonBlank = Field(description="Customer-facing call to action.")
    draft: NonBlank = Field(description="Vietnamese draft post text.")
    promotion_claims: list[PromotionClaim] = Field(description="All promotion claims in the post, or an empty list.")

    @field_validator("publish_time")
    @classmethod
    def _validate_publish_time(cls, value: time) -> time:
        if value.tzinfo is not None or value.second or value.microsecond:
            raise ValueError("Use Vietnam local time at minute precision without a UTC offset.")
        return value


class BriefCoverage(BaseModel):
    """Một ý trong yêu cầu của người dùng: bài nào đáp ứng, hoặc vì sao chưa làm được."""

    model_config = ConfigDict(extra="forbid")

    item: NonBlank = Field(description="One distinct topic, product, promotion or event asked for in the brief.")
    post_numbers: list[int] = Field(default_factory=list, description="1-based numbers of the posts covering it.")
    missing_reason: str = Field(
        default="", description="Short Vietnamese reason when the KB has no data for this item; empty when covered."
    )


class ContentPlan(BaseModel):
    """Lịch nội dung của một tháng với khung giờ duy nhất trên mỗi kênh."""

    model_config = ConfigDict(extra="forbid")

    month: PlanMonth
    posts: list[ContentPost] = Field(min_length=1)
    brief_coverage: list[BriefCoverage] = Field(
        default_factory=list, description="Every distinct item of the editorial brief, in order."
    )

    @model_validator(mode="after")
    def _validate_schedule(self) -> Self:
        year, month = map(int, self.month.split("-"))
        used_slots = set()
        for post in self.posts:
            if (post.publish_date.year, post.publish_date.month) != (year, month):
                raise PydanticCustomError(
                    "outside_requested_month", "All publication dates must be within the requested month."
                )
            slot = (post.channel, post.publish_date, post.publish_time)
            if slot in used_slots:
                raise PydanticCustomError(
                    "duplicate_channel_slot", "Publication slots must be unique within each channel."
                )
            used_slots.add(slot)
        return self
