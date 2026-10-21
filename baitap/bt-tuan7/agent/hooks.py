"""Hook/plugin: điểm cắm cho memory (A), compaction (B1), code mode (B2), sub-agent sau này.

Một plugin là object bất kỳ định nghĩa một số method dưới đây (không bắt buộc đủ):

    tools(registry)                         -> đăng ký tool của plugin
    on_session_start(agent)                 -> vd: inject MEMORY.md vào system
    before_llm_call(agent, messages)        -> trả list messages SẼ GỬI (không sửa history gốc)
    after_llm_call(agent, response)
    after_tool_call(agent, call, result)    -> trả result (có thể đã rút gọn/archive)
    on_turn_end(agent)                      -> vd: kiểm tra ngưỡng token để compact
    on_session_end(agent)                   -> vd: extractor trích memory từ transcript
"""
from __future__ import annotations

from typing import Any


class Hooks:
    def __init__(self) -> None:
        self.plugins: list[Any] = []

    def add(self, plugin: Any) -> None:
        self.plugins.append(plugin)

    def _each(self, method: str):
        for p in self.plugins:
            fn = getattr(p, method, None)
            if callable(fn):
                yield fn

    def call(self, method: str, *args: Any) -> None:
        for fn in self._each(method):
            fn(*args)

    def pipe(self, method: str, value: Any, *args: Any) -> Any:
        """Chuỗi biến đổi: output plugin trước là input plugin sau (theo thứ tự add)."""
        for fn in self._each(method):
            out = fn(*args, value)
            if out is not None:
                value = out
        return value
