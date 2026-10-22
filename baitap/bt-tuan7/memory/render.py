
"""Sinh Markdown view từ SQLite (MEMORY.md + memory/<topic>.md).
Không sửa tay các file sinh ra.
"""
from __future__ import annotations

import re
from pathlib import Path

from .store import MemoryStore

INDEX_MAX_CHARS = 2000


def render_index(store: MemoryStore) -> str:
    """Render index ngắn, chỉ gồm memory active."""
    header = "# MEMORY (quy ước dự án đang hiệu lực)\n"
    footer = (
        '\n\nChi tiết: gọi memory_read(topic). '
        'Tìm kiếm: gọi memory_search(query).'
    )

    grouped: dict[str, list] = {}
    for item in store.active():
        grouped.setdefault(item.topic, []).append(item)

    if not grouped:
        return header + "\nChưa có quy ước nào được lưu."

    lines = []
    for topic in sorted(grouped):
        items = sorted(grouped[topic], key=lambda item: item.key)
        pairs = "; ".join(
            f"{item.key}={item.value}" for item in items
        )
        lines.append(f"- {topic}: {pairs}")

    result = header
    omitted = False

    for line in lines:
        suffix = "\n... Dùng memory_search(query) để tìm quy ước khác." if omitted else ""
        candidate = result + line + "\n" + footer + suffix

        if len(candidate) > INDEX_MAX_CHARS:
            omitted = True
            continue

        result += line + "\n"

    if omitted:
        notice = "\n... Một số quy ước không hiển thị trong index."
        candidate = result.rstrip() + notice + footer
        if len(candidate) <= INDEX_MAX_CHARS:
            result = result.rstrip() + notice + footer
        else:
            result = result.rstrip() + footer
    else:
        result = result.rstrip() + footer

    if len(result) > INDEX_MAX_CHARS:
        result = result[:INDEX_MAX_CHARS - 1].rstrip() + "…"

    return result


def render_topic(store: MemoryStore, topic: str) -> str:
    """Render memory active và lịch sử superseded của một topic."""
    normalized_topic = topic.strip().lower()
    if not normalized_topic:
        return "# Memory\n\nTopic không được để trống."

    # search(include_superseded=True) lấy cả bản cũ; sau đó lọc topic
    # chính xác để tránh trộn các topic có tên gần giống nhau.
    found = store.search(normalized_topic, include_superseded=True)
    keys = sorted({
        item.key for item in found
        if item.topic == normalized_topic
    })

    if not keys:
        return (
            f"# {normalized_topic}\n\n"
            "Chưa có quy ước nào được lưu cho topic này."
        )

    active_lines: list[str] = []
    history_lines: list[str] = []

    for key in keys:
        for item in store.history(normalized_topic, key):
            if item.status == "active":
                active_lines.append(
                    f"- **{item.key}:** {item.value} "
                    f"(#{item.id}; source: {item.source}; "
                    f"session: {item.session_id or 'N/A'}; "
                    f"created_at: {item.created_at})"
                )
            else:
                history_lines.append(
                    f"- **{item.key}:** {item.value} "
                    f"(#{item.id}; superseded by "
                    f"#{item.superseded_by}; "
                    f"lý do: {item.reason or 'N/A'}; "
                    f"source: {item.source}; "
                    f"session: {item.session_id or 'N/A'}; "
                    f"created_at: {item.created_at})"
                )

    sections = [f"# {normalized_topic}", "## Đang hiệu lực"]

    if active_lines:
        sections.extend(active_lines)
    else:
        sections.append("Không có quy ước active.")

    sections.extend(["", "## Đã thay thế"])
    if history_lines:
        sections.extend(history_lines)
    else:
        sections.append("Chưa có lịch sử thay thế.")

    return "\n".join(sections)


def export(
    store: MemoryStore,
    out_dir: str | Path = "data/memory_md",
) -> list[Path]:
    """Ghi MEMORY.md và file của từng topic; trả về danh sách file."""
    output_dir = Path(out_dir)
    topic_dir = output_dir / "memory"
    topic_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []

    index_path = output_dir / "MEMORY.md"
    index_path.write_text(
        render_index(store) + "\n",
        encoding="utf-8",
    )
    written.append(index_path)

    for topic in store.topics():
        # Không cho topic tạo đường dẫn ra ngoài thư mục memory.
        safe_name = re.sub(
            r"[^a-zA-Z0-9_-]+", "_", topic
        ).strip("_")
        if not safe_name:
            continue

        topic_path = topic_dir / f"{safe_name}.md"
        topic_path.write_text(
            render_topic(store, topic) + "\n",
            encoding="utf-8",
        )
        written.append(topic_path)

    return written
