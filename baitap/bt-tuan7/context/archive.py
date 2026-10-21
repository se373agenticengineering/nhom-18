"""Lưu raw tool output ra đĩa để rút khỏi active context mà vẫn đọc lại được."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class ArchiveEntry:
    id: str          # vd: "a_3f9c1e"
    tool: str
    n_lines: int
    n_tokens: int
    summary: str     # 1 dòng, sinh không cần LLM (vd: 3 dòng chứa ERROR đầu tiên)
    path: Path


class Archive:
    def __init__(self, root: str | Path = "data/archive"):
        raise NotImplementedError

    def save(self, tool: str, content: str, session_id: str) -> ArchiveEntry:
        raise NotImplementedError

    def load(self, id: str, start_line: int = 0, max_lines: int = 200) -> str:
        raise NotImplementedError

    def placeholder(self, entry: ArchiveEntry) -> str:
        """Chuỗi thay thế trong context, vd:
        [archived a_3f9c1e: run_tests, 7000 dòng ~52k tokens | 3 FAILED: test_refresh... | read_archive("a_3f9c1e")]"""
        raise NotImplementedError
