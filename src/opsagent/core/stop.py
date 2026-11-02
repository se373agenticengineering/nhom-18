"""Điều kiện dừng của agent loop (slide buổi 3 "Agent fundamentals", trang 33–46).

Checklist harness chạy mỗi vòng, đúng thứ tự:

    # | chạy khi                 | kiểm gì                         | kết thúc        | loại
    0 | trước khi thực thi tool  | quyền / cần người duyệt         | needs_human     | bình thường
    1 | sau khi có observation   | tiêu chí hoàn thành (bằng code) | done            | bình thường
    2 | sau khi có observation   | (tool, args) trùng trong cửa sổ | loop            | bất thường
    3 | sau khi có observation   | đại lượng tiến triển đứng yên   | stalled         | bất thường
    4 | sau khi có observation   | vòng · token · thời gian · tiền | budget_exhausted| bất thường

Kiểm lặp (2) chạy trước khi thực thi tool của lượt, để lời gọi trùng không kịp có tác dụng phụ.
Câu trả lời bị validator chặn quá số lần sửa cũng tính là `stalled`.
Lỗi ngoài dự kiến (LLM, callback của caller) dừng với `error`.

Ngân sách kiểm CUỐI: đặt lên đầu thì lỗi nào cũng báo về "hết ngân sách" và mất chẩn đoán.
Ngân sách chỉ kiểm sau mỗi vòng: một lời gọi model hay tool chạy lâu không bị cắt giữa chừng
(timeout của từng tool do tool registry lo).
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class StopReason(StrEnum):
    DONE = "done"
    NEEDS_HUMAN = "needs_human"
    LOOP = "loop"
    STALLED = "stalled"
    BUDGET_EXHAUSTED = "budget_exhausted"
    ERROR = "error"

    @property
    def is_normal(self) -> bool:
        """Dừng bình thường (slide trang 42); kiểu còn lại phải log và bàn giao."""
        return self in (StopReason.DONE, StopReason.NEEDS_HUMAN)


class Usage(BaseModel):
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0

    def add(self, other: Usage) -> None:
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out
        self.cost_usd += other.cost_usd

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


class Budget(BaseModel):
    """Giới hạn cứng cho một run (slide trang 15). `None` = không giới hạn."""

    max_steps: int = 12
    max_tokens: int | None = 50_000
    max_seconds: float | None = 120.0
    max_cost_usd: float | None = 0.10

    def exceeded(self, steps: int, usage: Usage, elapsed_s: float) -> str | None:
        """Trả về mô tả giới hạn đầu tiên bị chạm, hoặc None."""
        if steps >= self.max_steps:
            return f"vòng {steps}/{self.max_steps}"
        if self.max_tokens is not None and usage.tokens >= self.max_tokens:
            return f"token {usage.tokens}/{self.max_tokens}"
        if self.max_seconds is not None and elapsed_s >= self.max_seconds:
            return f"thời gian {elapsed_s:.1f}s/{self.max_seconds:.0f}s"
        if self.max_cost_usd is not None and usage.cost_usd >= self.max_cost_usd:
            return f"chi phí ${usage.cost_usd:.4f}/${self.max_cost_usd:.2f}"
        return None


def fingerprint(tool: str, args: dict[str, Any]) -> tuple[str, str]:
    """Khoá so lặp: tên tool + args đã sắp xếp (lồng nhau cũng sắp)."""
    return tool, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)


class LoopDetector:
    """Phát hiện lặp theo action: cùng `(tool, args)` xuất hiện lại trong cửa sổ gần.

    So action chứ không so observation. Tool trong `poll_tools` (ví dụ đọc lại trạng thái
    chờ `confirmed`) được bỏ qua vì gọi lại là polling hợp lệ (slide trang 39).
    """

    def __init__(self, window: int = 6, repeat_k: int = 2, poll_tools: frozenset[str] = frozenset()):
        self.recent: deque[tuple[str, str]] = deque(maxlen=window)
        self.k = repeat_k
        self.poll_tools = poll_tools

    def check(self, tool: str, args: dict[str, Any], exempt: bool = False) -> bool:
        """Ghi nhận một lời gọi; True nếu đây là lần thứ `repeat_k` trong cửa sổ.

        `exempt=True`: gọi lại hợp lệ (thử lại sau lỗi retryable) — vẫn ghi nhận nhưng không báo lặp."""
        if tool in self.poll_tools:
            return False
        fp = fingerprint(tool, args)
        looped = not exempt and self.recent.count(fp) + 1 >= self.k
        self.recent.append(fp)
        return looped


@dataclass
class StallDetector:
    """Bế tắc: đại lượng tiến triển (do caller định nghĩa) đứng yên `stall_n` vòng liền.

    Bắt được kiểu "trace rất bận nhưng không tiến" mà LoopDetector bỏ sót (slide trang 40, 45).
    """

    stall_n: int = 4
    last: Any = None
    still: int = 0
    seen: bool = False

    def check(self, progress: Any) -> bool:
        if self.seen and progress == self.last:
            self.still += 1
        else:
            self.still = 0
        self.last, self.seen = progress, True
        return self.still >= self.stall_n
