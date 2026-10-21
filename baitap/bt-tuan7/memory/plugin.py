"""MemoryPlugin: cắm Challenge A vào Agent.

    agent = Agent(cfg, plugins=[MemoryPlugin(MemoryStore("data/memory.db"))])
"""
from __future__ import annotations

from agent.llm_client import LLMClient
from agent.tools import ToolRegistry

from .store import MemoryStore

MEMORY_INSTRUCTIONS = """## Memory dự án
Dưới đây là quy ước đã thống nhất (MEMORY.md). Tuân thủ chúng.
- Khi user chốt quy ước/quyết định mới: gọi memory_write.
- Khi quy ước thay đổi: gọi memory_search tìm bản cũ rồi memory_supersede.
- Cần chi tiết một chủ đề: gọi memory_read(topic).
"""


class MemoryPlugin:
    def __init__(self, store: MemoryStore, extractor_client: LLMClient | None = None,
                 md_dir: str = "data/memory_md", run_extractor: bool = True):
        self.store = store
        self.extractor_client = extractor_client
        self.md_dir = md_dir
        self.run_extractor = run_extractor

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký: memory_write(topic, key, value), memory_supersede(old_id, value, reason),
        memory_search(query), memory_read(topic). Ghi với source='agent' và agent.session_id —
        nên lưu tham chiếu agent ở on_session_start để lấy session_id."""
        raise NotImplementedError

    def on_session_start(self, agent) -> None:
        """Nối MEMORY_INSTRUCTIONS + render_index(store) vào agent.history[0]['content'] (system).
        Lưu text đã inject vào agent.state['memory_injected'] và agent.emit('memory_injected', {'text': ...})."""
        raise NotImplementedError

    def on_session_end(self, agent) -> None:
        """Nếu run_extractor: extract_ops + apply_ops (client = extractor_client hoặc agent.client),
        export Markdown, agent.emit('memory_extracted', {'ops': [...]})."""
        raise NotImplementedError
