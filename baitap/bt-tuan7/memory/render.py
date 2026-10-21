"""Sinh Markdown view từ SQLite (MEMORY.md + memory/<topic>.md). Không sửa tay các file sinh ra."""
from __future__ import annotations

from pathlib import Path

from .store import MemoryStore

INDEX_MAX_CHARS = 2000  # index luôn được inject nên phải ngắn


def render_index(store: MemoryStore) -> str:
    """MEMORY.md: mỗi topic 1 dòng, liệt kê quy ước active dạng `key: value`, gợi ý dùng memory_read(topic)
    để xem chi tiết. Không chứa bản superseded. Cắt ở INDEX_MAX_CHARS."""
    raise NotImplementedError


def render_topic(store: MemoryStore, topic: str) -> str:
    """memory/<topic>.md: bản active + lịch sử superseded (giá trị cũ, lý do, nguồn, thời điểm)."""
    raise NotImplementedError


def export(store: MemoryStore, out_dir: str | Path = "data/memory_md") -> list[Path]:
    """Ghi MEMORY.md và mọi topic file ra out_dir. Trả danh sách file đã ghi."""
    raise NotImplementedError
