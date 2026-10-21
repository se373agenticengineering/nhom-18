"""Lắp agent với các plugin đã chọn — dùng chung cho CLI, Web UI và script demo."""
from __future__ import annotations

from dataclasses import dataclass

from .builtin_tools import register_builtin_tools
from .config import AgentConfig
from .loop import Agent


@dataclass
class Features:
    memory: bool = False
    compaction: bool = False
    codemode: bool = False
    native_log_tools: bool = False  # baseline cho B2, không bật cùng codemode khi đo
    data_dir: str = "data"
    log_dir: str = "data/logs"


def build_agent(config: AgentConfig, features: Features | None = None, session_id: str | None = None) -> Agent:
    f = features or Features()
    agent = Agent(config, session_id=session_id)
    register_builtin_tools(agent.registry)
    # import trễ để module chưa xong không làm hỏng các tính năng khác
    if f.memory:
        from memory.plugin import MemoryPlugin
        from memory.store import MemoryStore
        agent.add_plugin(MemoryPlugin(MemoryStore(f"{f.data_dir}/memory.db"), md_dir=f"{f.data_dir}/memory_md"))
    if f.compaction:
        from context.archive import Archive
        from context.plugin import CompactionPlugin
        agent.add_plugin(CompactionPlugin(Archive(f"{f.data_dir}/archive")))
    if f.codemode:
        from codemode.plugin import CodeModePlugin
        agent.add_plugin(CodeModePlugin(f.log_dir))
    if f.native_log_tools:
        from codemode.plugin import NativeLogToolsPlugin
        agent.add_plugin(NativeLogToolsPlugin(f.log_dir))
    return agent


def find_plugin(agent: Agent, cls_name: str):
    """vd: find_plugin(agent, 'CompactionPlugin').compact_now(agent)"""
    return next((p for p in agent.hooks.plugins if type(p).__name__ == cls_name), None)
