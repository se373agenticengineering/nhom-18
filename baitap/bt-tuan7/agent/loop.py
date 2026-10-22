"""Core agent loop (tự viết): gọi model -> nhận tool call -> chạy tool -> trả kết quả -> lặp."""
from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

from .config import AgentConfig
from .hooks import Hooks
from .llm_client import LLMClient, OpenAICompatClient
from .tools import ToolRegistry
from .transcript import TranscriptWriter, read_transcript
from .types import Event, LLMResponse, Message, ToolCall, Usage

DEFAULT_SYSTEM_PROMPT = "Bạn là trợ lý kỹ thuật. Dùng tool khi cần dữ liệu thật; trả lời ngắn gọn, chính xác."
CANCELLED_RESULT = "CANCELLED: user đã dừng trước khi tool chạy."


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
        self._cancel = threading.Event()
        self.transcript = TranscriptWriter(config.log_dir, self.session_id) if config.log_dir else None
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

    def cancel(self) -> None:
        """Dừng run_iter đang chạy (gọi từ thread khác, vd nút Stop của Web UI)."""
        self._cancel.set()

    def _drain(self) -> Iterator[Event]:
        while self._pending:
            yield self._pending.pop(0)

    def _append(self, message: Message) -> None:
        self.history.append(message)
        if self.transcript:
            self.transcript.write("message", {"message": message})

    def start_session(self) -> None:
        if not self._started:
            self._started = True
            if self.transcript:
                self.transcript.write("session_start", {"model": self.config.model, "base_url": self.config.base_url,
                                                        "tool_mode": self.config.tool_mode,
                                                        "tools": self.registry.names(), "system": self.history[0]})
            self.hooks.call("on_session_start", self)

    def end_session(self) -> list[Event]:
        """Gọi on_session_end; trả các event plugin phát ra (vd memory_extracted)."""
        self.hooks.call("on_session_end", self)
        events = list(self._drain())
        if self.transcript:
            for ev in events:
                self.transcript.write("event", {"type": ev.type, "data": ev.data})
            self.transcript.write("session_end", {"usage_total": self.usage_total.__dict__})
        return events

    def run(self, user_input: str) -> str:
        final = ""
        for ev in self.run_iter(user_input):
            if ev.type == "final":
                final = ev.data["content"]
        return final

    def run_iter(self, user_input: str) -> Iterator[Event]:
        self._cancel.clear()
        try:
            for ev in self._run(user_input):
                if self.transcript and ev.type != "text_delta":
                    self.transcript.write("event", {"type": ev.type, "data": ev.data})
                yield ev
        finally:
            # Snapshot sau mỗi lượt: resume dùng bản này, kể cả khi plugin compaction đã thay history.
            if self.transcript:
                self.transcript.write("history", {"messages": self.history,
                                                  "usage_total": self.usage_total.__dict__})

    def resume(self, path: str | Path) -> int:
        """Nạp lại history từ transcript JSONL để chạy tiếp session cũ; ghi tiếp vào cùng file.

        Lấy snapshot "history" mới nhất rồi cộng các message ghi sau nó. Không gọi lại on_session_start
        (memory đã nằm trong system message của snapshot). Trả số message đã nạp.
        """
        path = Path(path)
        rows = read_transcript(path)
        last = max((i for i, r in enumerate(rows) if r["kind"] == "history"), default=None)
        if last is not None:
            history = list(rows[last]["messages"])
            self.usage_total = Usage(**rows[last].get("usage_total", {}))
            tail = rows[last + 1:]
        else:
            start = next((r for r in rows if r["kind"] == "session_start"), None)
            history = [start["system"] if start else self.history[0]]
            tail = rows
        history += [r["message"] for r in tail if r["kind"] == "message"]
        self.history = _repair_tool_pairs(history)
        self.session_id = path.stem
        if self.config.log_dir or self.transcript:
            self.transcript = TranscriptWriter(path.parent, self.session_id)
            self.transcript.write("session_resume", {"n_messages": len(self.history)})
        self._started = True
        return len(self.history)

    def _run(self, user_input: str) -> Iterator[Event]:
        self.start_session()
        yield from self._drain()
        self._append({"role": "user", "content": user_input})

        for turn in range(1, self.config.max_turns + 1):
            if self._cancel.is_set():
                yield Event("cancelled", {"turn": turn})
                return
            messages = self.hooks.pipe("before_llm_call", list(self.history), self)
            yield from self._drain()
            tools = self.registry.schemas()
            yield Event("llm_call", {"turn": turn, "n_messages": len(messages), "n_tools": len(tools)})
            try:
                resp = yield from self._call_llm(messages, tools)
            except Exception as e:  # noqa: BLE001
                yield Event("error", {"message": f"{type(e).__name__}: {e}"})
                return
            if resp is None:
                yield Event("cancelled", {"turn": turn})
                return
            self.last_usage = resp.usage
            self.usage_total = self.usage_total + resp.usage
            self.hooks.call("after_llm_call", self, resp)
            yield Event("llm_response", {"turn": turn, "content": resp.content,
                                         "tool_calls": [c.__dict__ for c in resp.tool_calls],
                                         "usage": resp.usage.__dict__})

            self._append(self._assistant_message(resp))
            if not resp.tool_calls:
                self.hooks.call("on_turn_end", self)
                yield from self._drain()
                yield Event("final", {"content": resp.content, "turns": turn,
                                      "usage_total": self.usage_total.__dict__})
                return

            for call in resp.tool_calls:
                yield Event("tool_call", {"id": call.id, "name": call.name, "arguments": call.arguments})
            # Hủy giữa chừng vẫn phải trả kết quả cho mọi tool_call, nếu không history không hợp lệ với API.
            cancelled = self._cancel.is_set()
            results = [CANCELLED_RESULT] * len(resp.tool_calls) if cancelled else self._execute(resp.tool_calls)
            for call, result in zip(resp.tool_calls, results):
                if not cancelled:
                    result = self.hooks.pipe("after_tool_call", result, self, call)
                yield from self._drain()
                yield Event("tool_result", {"id": call.id, "name": call.name, "result": result})
                self._append(self._tool_message(call, result))
            if cancelled:
                yield Event("cancelled", {"turn": turn})
                return
            self.hooks.call("on_turn_end", self)
            yield from self._drain()

        msg = f"Dừng: vượt quá max_turns={self.config.max_turns}."
        yield Event("error", {"message": msg})

    def _call_llm(self, messages: list[Message], tools: list[dict[str, Any]]):
        """Generator con: yield text_delta khi stream; trả LLMResponse, hoặc None nếu bị hủy giữa stream."""
        stream_fn = getattr(self.client, "chat_stream", None)
        if not (self.config.stream and callable(stream_fn)):
            return self.client.chat(messages, tools)
        resp: LLMResponse | None = None
        for item in stream_fn(messages, tools):
            if self._cancel.is_set():
                return None
            if isinstance(item, LLMResponse):
                resp = item
            else:
                yield Event("text_delta", {"text": item})
        if resp is None:
            raise RuntimeError("stream kết thúc mà không có response")
        return resp

    def _execute(self, calls: list[ToolCall]) -> list[str]:
        """Chạy tool; nhiều call trong một lượt thì song song, giữ đúng thứ tự kết quả."""
        if len(calls) == 1 or not self.config.parallel_tools:
            return [self.registry.execute(c.name, c.arguments) for c in calls]
        with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
            return list(pool.map(lambda c: self.registry.execute(c.name, c.arguments), calls))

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


def _repair_tool_pairs(history: list[Message]) -> list[Message]:
    """Session bị ngắt giữa chừng có thể còn tool_call chưa có kết quả -> thêm kết quả CANCELLED."""
    out: list[Message] = []
    pending: list[str] = []
    for m in history:
        if pending and m.get("role") != "tool":
            out += [{"role": "tool", "tool_call_id": cid, "content": CANCELLED_RESULT} for cid in pending]
            pending = []
        if m.get("role") == "tool" and m.get("tool_call_id") in pending:
            pending.remove(m["tool_call_id"])
        out.append(m)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            pending = [tc["id"] for tc in m["tool_calls"]]
    out += [{"role": "tool", "tool_call_id": cid, "content": CANCELLED_RESULT} for cid in pending]
    return out
