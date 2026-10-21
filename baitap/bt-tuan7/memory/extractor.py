"""Harness tự trích memory từ transcript cuối session (out-of-band curation)."""
from __future__ import annotations

from dataclasses import dataclass

from agent.llm_client import LLMClient
from agent.types import Message

from .store import MemoryStore

EXTRACT_PROMPT = """Đọc transcript và liệt kê quy ước/quyết định dự án MỚI được chốt hoặc THAY ĐỔI.
Bỏ qua câu hỏi, thử nghiệm, ý kiến chưa chốt. Memory hiện có:
{existing}

Trả về DUY NHẤT JSON: {{"ops": [{{"op": "add", "topic": "...", "key": "...", "value": "..."}},
{{"op": "supersede", "old_id": 3, "value": "...", "reason": "..."}}]}}"""


@dataclass
class MemoryOp:
    op: str  # add | supersede
    topic: str | None = None
    key: str | None = None
    value: str = ""
    old_id: int | None = None
    reason: str | None = None


def extract_ops(client: LLMClient, transcript: list[Message], store: MemoryStore) -> list[MemoryOp]:
    """Gọi LLM 1 lần (không tool) với EXTRACT_PROMPT; parse JSON an toàn (lỗi -> trả [])."""
    raise NotImplementedError


def apply_ops(store: MemoryStore, ops: list[MemoryOp], session_id: str) -> list[int]:
    """Áp dụng ops với source='extractor'. Trả id các bản ghi mới tạo."""
    raise NotImplementedError
