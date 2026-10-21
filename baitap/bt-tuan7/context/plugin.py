"""CompactionPlugin: cắm Challenge B1 vào Agent.

    plugin = CompactionPlugin()
    agent = Agent(cfg, plugins=[plugin])
    plugin.compact_now(agent)   # /compact thủ công (CLI, nút Web UI)
"""
from __future__ import annotations

from agent.tools import ToolRegistry
from agent.types import ToolCall

from .archive import Archive
from .compactor import CompactReport


class CompactionPlugin:
    def __init__(self, archive: Archive | None = None, threshold: float = 0.7,
                 tool_output_budget: int = 8000, max_tool_output_tokens: int = 4000,
                 keep_recent_turns: int = 2):
        self.archive = archive
        self.threshold = threshold                    # tỉ lệ agent.config.context_limit
        self.tool_output_budget = tool_output_budget  # tổng token tool output trong history
        self.max_tool_output_tokens = max_tool_output_tokens  # 1 output vượt mức -> truncate ngay
        self.keep_recent_turns = keep_recent_turns

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký read_archive(id, start_line=0, max_lines=200) và checkpoint(note) — tool checkpoint
        cho agent tự báo hết milestone, đặt cờ để on_turn_end compact với reason='milestone'."""
        raise NotImplementedError

    def after_tool_call(self, agent, call: ToolCall, result: str) -> str:
        """Output > max_tool_output_tokens: archive bản đầy đủ, trả truncate_output + placeholder."""
        raise NotImplementedError

    def on_turn_end(self, agent) -> None:
        """Kiểm tra: count_tokens(history) > threshold*context_limit, tool output > budget, hoặc cờ milestone
        -> self.compact(agent, reason)."""
        raise NotImplementedError

    def compact_now(self, agent) -> CompactReport:
        return self.compact(agent, "manual")

    def compact(self, agent, reason: str) -> CompactReport:
        """prune -> checkpoint (truyền checkpoint trước đó nếu có) -> rebuild -> gán agent.history.
        Lưu agent.state['checkpoint'], thêm vào agent.state['compactions'],
        agent.emit('compacted', {...report, 'checkpoint': checkpoint.to_markdown()})."""
        raise NotImplementedError
