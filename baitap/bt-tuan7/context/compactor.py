"""Compaction theo tầng (Challenge B1). Spec: docs/tasks/B1-compact.md

Tầng 1 prune  : tool output cũ -> placeholder archive (không gọi LLM)
Tầng 2 truncate: output dài còn lại -> giữ dòng lỗi chính
Tầng 3 checkpoint: LLM điền Checkpoint theo schema
Tầng 4 rebuild : system + checkpoint + N turn gần nhất
"""
from __future__ import annotations

from dataclasses import dataclass, field

from agent.llm_client import LLMClient
from agent.types import Message

from .archive import Archive


@dataclass
class Checkpoint:
    goal: str
    current_state: str
    constraints: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    failed_attempts: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    next_action: str = ""

    REQUIRED = ("goal", "current_state", "next_action")

    def to_markdown(self) -> str:
        raise NotImplementedError


@dataclass
class CompactReport:
    reason: str               # auto_threshold | auto_tool_output | manual | milestone
    tokens_before: int
    tokens_after: int
    pruned: int               # số tool output đã archive
    checkpoint: Checkpoint | None


def count_tokens(messages: list[Message]) -> int:
    """Dùng agent.llm_client.estimate_tokens (hoặc tiktoken nếu muốn chính xác hơn)."""
    raise NotImplementedError


def split_turns(history: list[Message]) -> list[list[Message]]:
    """Tách history (bỏ system) thành các turn bắt đầu bằng message role=user.
    QUAN TRỌNG: không được tách assistant(tool_calls) khỏi các message role=tool đi kèm."""
    raise NotImplementedError


def prune_tool_outputs(history: list[Message], archive: Archive, session_id: str,
                       keep_recent_turns: int = 2, min_tokens: int = 500) -> tuple[list[Message], int]:
    """Tầng 1: tool output > min_tokens nằm ngoài keep_recent_turns -> archive + placeholder."""
    raise NotImplementedError


def truncate_output(text: str, max_lines: int = 40) -> str:
    """Tầng 2: giữ dòng chứa ERROR/FAIL/Exception/Traceback + vài dòng đầu/cuối."""
    raise NotImplementedError


def make_checkpoint(client: LLMClient, history: list[Message], previous: Checkpoint | None = None) -> Checkpoint:
    """Tầng 3: gọi LLM trả JSON đúng schema; thiếu trường REQUIRED -> gọi lại tối đa 2 lần."""
    raise NotImplementedError


def rebuild(history: list[Message], checkpoint: Checkpoint, keep_recent_turns: int = 2) -> list[Message]:
    """Tầng 4: [system gốc, system 'CHECKPOINT ...', *các turn gần nhất nguyên vẹn]."""
    raise NotImplementedError
