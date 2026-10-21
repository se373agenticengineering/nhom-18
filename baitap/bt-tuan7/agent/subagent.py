"""Sub-agent: bọc một Agent con thành tool của agent cha.

Agent con có context riêng (history mới mỗi lần gọi), chỉ trả câu trả lời cuối về cho cha —
raw tool output của con không đi vào context của cha (cùng ý tưởng Code Mode).

    def make_log_analyst() -> Agent:
        a = Agent(cfg, system_prompt="Bạn phân tích log...")
        a.add_plugin(CodeModePlugin("data/logs"))
        return a

    as_tool(parent.registry, "delegate_log_analysis", "Giao câu hỏi về log cho agent phân tích log.", make_log_analyst)
"""
from __future__ import annotations

from typing import Callable

from .loop import Agent
from .tools import Tool, ToolRegistry


def as_tool(registry: ToolRegistry, name: str, description: str, make_agent: Callable[[], Agent],
            max_result_chars: int = 4000) -> Tool:
    def run_subagent(task: str) -> str:
        child = make_agent()
        final, error, turns = "", "", 0
        for ev in child.run_iter(task):
            if ev.type == "final":
                final, turns = ev.data["content"], ev.data["turns"]
            elif ev.type in ("error", "cancelled"):
                error = ev.data.get("message", ev.type)
        child.end_session()
        if not final:
            return f"ERROR: sub-agent '{name}' không hoàn thành: {error or 'không có câu trả lời'}"
        u = child.usage_total
        if len(final) > max_result_chars:
            final = final[:max_result_chars] + "\n... (đã cắt)"
        return f"{final}\n[sub-agent {name}: {turns} turn, {u.prompt_tokens} prompt tokens]"

    return registry.register(Tool(
        name=name,
        description=description,
        parameters={"type": "object",
                    "properties": {"task": {"type": "string", "description": "Nhiệm vụ đầy đủ, tự chứa ngữ cảnh"}},
                    "required": ["task"]},
        fn=run_subagent,
    ))
