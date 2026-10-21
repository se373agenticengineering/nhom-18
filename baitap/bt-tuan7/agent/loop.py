"""Core agent loop (tự viết): gọi model -> nhận tool call -> chạy tool -> trả kết quả -> lặp."""
from __future__ import annotations

import json
import uuid
from typing import Any, Iterator

from .config import AgentConfig
from .hooks import Hooks
from .llm_client import LLMClient, OpenAICompatClient
from .tools import ToolRegistry
from .types import Event, LLMResponse, Message, ToolCall, Usage

DEFAULT_SYSTEM_PROMPT = "Bạn là trợ lý kỹ thuật. Dùng tool khi cần dữ liệu thật; trả lời ngắn gọn, chính xác."


class Agent:
    def __init__(
        self,
        config: AgentConfig,
        client: LLMClient | None = None,
        registry: ToolRegistry | None = None,
        plugins: list[Any] | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        session_id: str | None = None,
    ):
        self.config = config
        self.client = client or OpenAICompatClient(config)
        self.registry = registry or ToolRegistry()
        self.hooks = Hooks()
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.system_prompt = system_prompt
        # history = toàn bộ transcript; plugin compaction được phép thay thế list này
        self.history: list[Message] = [{"role": "system", "content": system_prompt}]
        self.usage_total = Usage()
        self.last_usage = Usage()
        self.state: dict[str, Any] = {}  # chỗ để plugin lưu trạng thái riêng
        self._pending: list[Event] = []  # event do plugin phát qua emit()
        for p in plugins or []:
            self.add_plugin(p)
        self._started = False

    def add_plugin(self, plugin: Any) -> None:
        self.hooks.add(plugin)
        if callable(getattr(plugin, "tools", None)):
            plugin.tools(self.registry)

    def emit(self, type: str, data: dict[str, Any]) -> None:
        """Plugin phát event riêng (vd memory_injected, compacted); run_iter sẽ yield ra."""
        self._pending.append(Event(type, data))

    def _drain(self) -> Iterator[Event]:
        while self._pending:
            yield self._pending.pop(0)

    def start_session(self) -> None:
        if not self._started:
            self._started = True
            self.hooks.call("on_session_start", self)

    def end_session(self) -> list[Event]:
        """Gọi on_session_end; trả các event plugin phát ra (vd memory_extracted)."""
        self.hooks.call("on_session_end", self)
        return list(self._drain())

    def run(self, user_input: str) -> str:
        final = ""
        for ev in self.run_iter(user_input):
            if ev.type == "final":
                final = ev.data["content"]
        return final

    def run_iter(self, user_input: str) -> Iterator[Event]:
        self.start_session()
        yield from self._drain()
        self.history.append({"role": "user", "content": user_input})

        for turn in range(1, self.config.max_turns + 1):
            messages = self.hooks.pipe("before_llm_call", list(self.history), self)
            yield from self._drain()
            tools = self.registry.schemas()
            yield Event("llm_call", {"turn": turn, "n_messages": len(messages), "n_tools": len(tools)})
            try:
                resp: LLMResponse = self.client.chat(messages, tools)
            except Exception as e:  # noqa: BLE001
                yield Event("error", {"message": f"{type(e).__name__}: {e}"})
                return
            self.last_usage = resp.usage
            self.usage_total = self.usage_total + resp.usage
            self.hooks.call("after_llm_call", self, resp)
            yield Event("llm_response", {"turn": turn, "content": resp.content,
                                         "tool_calls": [c.__dict__ for c in resp.tool_calls],
                                         "usage": resp.usage.__dict__})

            self.history.append(self._assistant_message(resp))
            if not resp.tool_calls:
                self.hooks.call("on_turn_end", self)
                yield from self._drain()
                yield Event("final", {"content": resp.content, "turns": turn,
                                      "usage_total": self.usage_total.__dict__})
                return

            for call in resp.tool_calls:
                yield Event("tool_call", {"id": call.id, "name": call.name, "arguments": call.arguments})
                result = self.registry.execute(call.name, call.arguments)
                result = self.hooks.pipe("after_tool_call", result, self, call)
                yield from self._drain()
                yield Event("tool_result", {"id": call.id, "name": call.name, "result": result})
                self.history.append(self._tool_message(call, result))
            self.hooks.call("on_turn_end", self)
            yield from self._drain()

        msg = f"Dừng: vượt quá max_turns={self.config.max_turns}."
        yield Event("error", {"message": msg})

    # Format message phụ thuộc tool_mode: native dùng role=tool, prompt mode dùng role=user.
    def _assistant_message(self, resp: LLMResponse) -> Message:
        if self.config.tool_mode == "prompt" or not resp.tool_calls:
            return {"role": "assistant", "content": resp.content}
        return {
            "role": "assistant",
            "content": resp.content or None,
            "tool_calls": [{"id": c.id, "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                           for c in resp.tool_calls],
        }

    def _tool_message(self, call: ToolCall, result: str) -> Message:
        if self.config.tool_mode == "prompt":
            return {"role": "user", "content": f"[Kết quả tool {call.name}]\n{result}"}
        return {"role": "tool", "tool_call_id": call.id, "content": result}
