"""Ghi lịch Marketing đã duyệt vào một Google Calendar thử nghiệm riêng."""

from __future__ import annotations

import hashlib
import html
import os
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from opsagent.marketing.schemas import ContentPlan

_TZ = "Asia/Ho_Chi_Minh"


class CalendarSyncError(Exception):
    """Lỗi đồng bộ với thông báo an toàn để hiển thị trên Web."""


class GoogleCalendar:
    """Adapter Calendar v3 sử dụng OAuth access token do máy chủ cấp."""

    def __init__(self, calendar_id: str, token: str, *, transport: httpx.BaseTransport | None = None):
        if not calendar_id.strip() or calendar_id.strip().lower() == "primary" or not token.strip():
            raise CalendarSyncError("Cần cấu hình ID lịch thử nghiệm riêng và access token Google Calendar.")
        self.calendar_id = calendar_id.strip()
        self._token = token.strip()
        self._transport = transport

    @classmethod
    def from_env(cls) -> GoogleCalendar:
        return cls(os.getenv("OPSAGENT_MARKETING_CALENDAR_ID", ""), os.getenv("OPSAGENT_MARKETING_CALENDAR_TOKEN", ""))

    def write(self, approval_id: str, plan: ContentPlan) -> None:
        url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(self.calendar_id, safe='')}/events"
        try:
            with httpx.Client(
                timeout=10, headers={"Authorization": f"Bearer {self._token}"}, transport=self._transport
            ) as client:
                for number, post in enumerate(plan.posts, start=1):
                    event_id = hashlib.sha256(f"opsagent:uc10:{approval_id}:{number}".encode()).hexdigest()
                    start = datetime.combine(post.publish_date, post.publish_time, tzinfo=ZoneInfo(_TZ))
                    source = {"opsagentApproval": approval_id, "opsagentPost": str(number)}
                    event = {
                        "id": event_id,
                        "summary": f"[{post.channel}] {post.topic}",
                        "description": html.escape(post.draft) + "\n\nCTA: " + html.escape(post.cta),
                        "start": {"dateTime": start.isoformat(), "timeZone": _TZ},
                        "end": {"dateTime": (start + timedelta(minutes=15)).isoformat(), "timeZone": _TZ},
                        "extendedProperties": {"private": source},
                    }
                    response = client.post(url, params={"sendUpdates": "none"}, json=event)
                    if response.status_code == 409:
                        existing = client.get(f"{url}/{event_id}")
                        existing.raise_for_status()
                        saved = existing.json()
                        if (
                            not isinstance(saved, dict)
                            or (saved.get("extendedProperties") or {}).get("private") != source
                            or saved.get("status") == "cancelled"
                        ):
                            raise CalendarSyncError("Sự kiện đã tồn tại nhưng không khớp phiếu đã duyệt.")
                    else:
                        response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise CalendarSyncError(f"Google Calendar trả lỗi HTTP {exc.response.status_code}.") from exc
        except (httpx.RequestError, ValueError) as exc:
            raise CalendarSyncError("Không nhận được phản hồi hợp lệ từ Google Calendar.") from exc
