"""Kênh gửi tin cho báo cáo định kỳ (contracts §6 `send_chat_message`).

Workflow chỉ biết giao diện `ChatSender`; gateway Telegram/web cắm vào sau. Tin nào cũng đi dưới `Identity` của chủ
job (`channel="scheduler"`). Chống gửi trùng nằm ở `RunStore` (khoá `job_id:period:recipient` ghi **trước** khi gửi),
không phụ thuộc kênh: Telegram không có idempotency key phía server.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from opsagent.core.schemas import Identity


class SendError(Exception):
    """Gửi lỗi. `retryable` = kênh báo lỗi tạm thời (timeout, quá tải), thử lại được."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


ChatSender = Callable[[Identity, str, str], None]  # (danh tính người gửi, user_id người nhận, nội dung)


@dataclass
class RecordingChannel:
    """Kênh giả để eval và demo: ghi lại tin đã gửi, cho phép chèn lỗi theo kịch bản."""

    messages: list[tuple[str, str]] = field(default_factory=list)  # (user_id, text)
    failures: list[SendError] = field(default_factory=list)  # mỗi lần gửi lấy một lỗi ra ném, hết thì gửi được

    def __call__(self, sender: Identity, user_id: str, text: str) -> None:
        if self.failures:
            raise self.failures.pop(0)
        self.messages.append((user_id, text))

    def sent_to(self, user_id: str) -> list[str]:
        return [text for uid, text in self.messages if uid == user_id]
