"""SQLite memory store — nguồn dữ liệu chính của Challenge A. Spec: docs/tasks/A-memory.md"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    topic          TEXT NOT NULL,              -- vd: stack, auth, api, preferences
    key            TEXT NOT NULL,              -- vd: database, auth_method
    value          TEXT NOT NULL,              -- vd: "PostgreSQL"
    status         TEXT NOT NULL DEFAULT 'active',  -- active | superseded
    superseded_by  INTEGER REFERENCES memories(id),
    reason         TEXT,                       -- lý do thay thế
    source         TEXT NOT NULL,              -- agent | extractor | user
    session_id     TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mem_topic_key ON memories(topic, key, status);
"""


@dataclass
class MemoryItem:
    id: int
    topic: str
    key: str
    value: str
    status: str
    superseded_by: int | None
    reason: str | None
    source: str
    session_id: str | None
    created_at: str


class MemoryStore:
    def __init__(self, db_path: str | Path = "data/memory.db"):
        raise NotImplementedError

    def add(self, topic: str, key: str, value: str, source: str, session_id: str | None = None) -> MemoryItem:
        """Thêm memory mới. Nếu (topic, key) đã có bản active cùng value -> trả bản cũ (khử trùng).
        Nếu đã có bản active KHÁC value -> gọi supersede thay vì tạo bản active thứ hai."""
        raise NotImplementedError

    def supersede(self, old_id: int, new_value: str, reason: str, source: str,
                  session_id: str | None = None) -> MemoryItem:
        """Tạo bản mới active, đánh dấu bản cũ superseded + superseded_by. Không xóa bản cũ."""
        raise NotImplementedError

    def get(self, id: int) -> MemoryItem | None:
        raise NotImplementedError

    def active(self, topic: str | None = None) -> list[MemoryItem]:
        raise NotImplementedError

    def search(self, query: str, include_superseded: bool = False) -> list[MemoryItem]:
        """Tìm theo LIKE trên topic/key/value."""
        raise NotImplementedError

    def history(self, topic: str, key: str) -> list[MemoryItem]:
        """Mọi phiên bản của (topic, key), cũ -> mới."""
        raise NotImplementedError

    def topics(self) -> list[str]:
        raise NotImplementedError
