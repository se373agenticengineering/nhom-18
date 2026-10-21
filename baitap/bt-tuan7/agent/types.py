"""Kiểu dữ liệu dùng chung giữa các module (interface cả nhóm thống nhất)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Message giữ đúng format OpenAI Chat Completions: {"role": ..., "content": ..., ...}
Message = dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    estimated: bool = False  # True khi provider không trả usage, phải tự ước lượng

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
            self.cached_tokens + other.cached_tokens,
            self.estimated or other.estimated,
        )


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    raw: Any = None


@dataclass
class Event:
    """Sự kiện phát ra trong loop; CLI in ra, Web UI stream qua SSE."""
    type: str  # llm_call | llm_response | tool_call | tool_result | final | error
    data: dict[str, Any]
