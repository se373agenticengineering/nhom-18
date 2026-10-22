
"""MemoryPlugin: cắm Challenge A vào Agent."""
from __future__ import annotations

import json
import logging
from typing import Any

from agent.llm_client import LLMClient
from agent.tools import ToolRegistry

from .extractor import apply_ops, extract_ops
from .render import export, render_index, render_topic
from .store import MemoryStore

logger = logging.getLogger(__name__)

MEMORY_INSTRUCTIONS = """## Memory dự án
Dưới đây là quy ước đã thống nhất (MEMORY.md). Tuân thủ chúng.
- Khi user chốt quy ước/quyết định mới: gọi memory_write.
- Khi quy ước thay đổi: gọi memory_search tìm bản cũ rồi memory_supersede.
- Cần chi tiết một chủ đề: gọi memory_read(topic).
- Chỉ coi bản active là quy ước hiện hành; bản superseded chỉ dùng để tra cứu lịch sử.
- Không tự bịa quy ước, ID hoặc lý do thay đổi.
"""


class MemoryPlugin:
    def __init__(
        self,
        store: MemoryStore,
        extractor_client: LLMClient | None = None,
        md_dir: str = "data/memory_md",
        run_extractor: bool = True,
    ):
        self.store = store
        self.extractor_client = extractor_client
        self.md_dir = md_dir
        self.run_extractor = run_extractor
        self._agent: Any | None = None

    def _export(self) -> None:
        """Xuất Markdown; không để lỗi export làm hỏng thao tác memory."""
        try:
            export(self.store, self.md_dir)
        except Exception:
            logger.exception("Failed to export memory Markdown")

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký bốn memory tool vào ToolRegistry."""

        @registry.tool()
        def memory_write(topic: str, key: str, value: str) -> str:
            """Lưu quy ước mới hoặc cập nhật quy ước đang có."""
            try:
                agent = self._agent
                session_id = getattr(agent, "session_id", None)

                normalized_topic = topic.strip().lower()
                normalized_key = key.strip().lower()

                previous = next(
                    (
                        item
                        for item in self.store.active(normalized_topic)
                        if item.key == normalized_key
                    ),
                    None,
                )

                item = self.store.add(
                    topic=topic,
                    key=key,
                    value=value,
                    source="agent",
                    session_id=session_id,
                )

                self._export()

                if previous is not None and previous.id == item.id:
                    return f"unchanged #{item.id}"

                if previous is not None:
                    return f"superseded #{previous.id} -> #{item.id}"

                return (
                    f"saved #{item.id} "
                    f"{item.topic}.{item.key} = {item.value}"
                )
            except Exception as exc:
                return f"ERROR: {type(exc).__name__}: {exc}"

        @registry.tool()
        def memory_supersede(
            old_id: int, value: str, reason: str
        ) -> str:
            """Thay thế một memory active, giữ lại lịch sử bản cũ."""
            try:
                old = self.store.get(old_id)
                if old is None:
                    return f"ERROR: memory #{old_id} does not exist"
                if old.status != "active":
                    return f"ERROR: memory #{old_id} is already superseded"

                item = self.store.supersede(
                    old_id=old_id,
                    new_value=value,
                    reason=reason,
                    source="agent",
                    session_id=getattr(self._agent, "session_id", None),
                )

                self._export()
                return f"superseded #{old_id} -> #{item.id}"
            except Exception as exc:
                return f"ERROR: {type(exc).__name__}: {exc}"

        @registry.tool()
        def memory_search(query: str) -> str:
            """Tìm các quy ước active theo topic, key hoặc value."""
            try:
                items = self.store.search(query, include_superseded=False)
                if not items:
                    return "Không tìm thấy memory active phù hợp."

                return "\n".join(
                    f"#{item.id} {item.topic}.{item.key} = {item.value}"
                    for item in items
                )
            except Exception as exc:
                return f"ERROR: {type(exc).__name__}: {exc}"

        @registry.tool()
        def memory_read(topic: str) -> str:
            """Đọc quy ước hiện hành và lịch sử superseded của một topic."""
            try:
                return render_topic(self.store, topic)
            except Exception as exc:
                return f"ERROR: {type(exc).__name__}: {exc}"

    def on_session_start(self, agent) -> None:
        """Inject index vào system message và phát event memory_injected."""
        self._agent = agent

        index = render_index(self.store)
        injected = f"{MEMORY_INSTRUCTIONS}\n\n{index}"

        if not agent.history or agent.history[0].get("role") != "system":
            raise ValueError("Agent history must start with a system message")

        original = agent.history[0].get("content", "")
        # Không nối lặp lại nếu hook bị gọi lại trên cùng system message.
        marker = "## Memory dự án"
        if marker not in original:
            agent.history[0]["content"] = f"{original}\n\n{injected}".strip()

        actual_system = agent.history[0]["content"]
        agent.state["memory_injected"] = actual_system

        agent.emit("memory_injected", {"text": actual_system})

    def on_session_end(self, agent) -> None:
        """Trích xuất memory cuối session, xuất Markdown và phát event."""
        if not self.run_extractor:
            return

        client = self.extractor_client or agent.client

        try:
            ops = extract_ops(client, agent.history, self.store)
            created_ids = apply_ops(self.store, ops, agent.session_id)
            self._export()

            serializable_ops = [
                {
                    "op": op.op,
                    "topic": op.topic,
                    "key": op.key,
                    "value": op.value,
                    "old_id": op.old_id,
                    "reason": op.reason,
                }
                for op in ops
            ]

            agent.emit(
                "memory_extracted",
                {
                    "ops": serializable_ops,
                    "created_ids": created_ids,
                    "session_id": agent.session_id,
                },
            )
        except Exception as exc:
            # Extractor là lưới an toàn; không làm crash việc kết thúc session.
            logger.exception("MemoryPlugin extractor failed")
            agent.emit(
                "memory_extracted",
                {
                    "ops": [],
                    "created_ids": [],
                    "error": f"{type(exc).__name__}: {exc}",
                    "session_id": agent.session_id,
                },
            )
