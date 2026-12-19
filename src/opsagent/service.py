"""Lớp service dùng chung cho web (FastAPI) và sau này Telegram bot: start_run / get_run / event bus.

API và bot chỉ gọi service, không gọi agent trực tiếp. Mỗi run chạy trong một thread riêng;
mỗi vòng của agent loop được đẩy lên event bus qua `BusTracer` để stream SSE.

Điểm cắm agent: `Agent` (Protocol) — truyền vào `RunService(agent=...)`. Hai mẫu cắm:
- `LoopAgent`: bọc một `AgentLoop` (agent phòng ban chạy harness #86), trả `LoopResult`.
- `WorkflowAgent`: bọc workflow có `review(identity, message, submitted_at, run_id=...)` trả dict
  (vd `HRWorkflow` của UC-03, PR #112), không phải sửa workflow.
Khi chưa cắm agent thật, mặc định dùng `build_echo_agent()` chạy AgentLoop với LLM giả.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from opsagent.core.loop import AgentLoop, LoopConfig, LoopResult, Tracer
from opsagent.core.schemas import VN_TZ, ErrorInfo, Identity, LLMResponse, Message, ToolCall, ToolResult, Usage
from opsagent.core.trace import Tracer as JsonlTracer
from opsagent.core.trace import redact
from opsagent.policy import audit

RunStatus = Literal["running", "finished", "failed"]


def dev_identity(**overrides: Any) -> Identity:
    """Danh tính giả lập cho dev/test. Gateway thật (web session, Telegram) tự sinh `Identity`."""
    base = dict(user_id="emp_017", department="hr", role="staff", branch="q1", channel="web", channel_user_id="dev")
    return Identity(**{**base, **overrides})


# Kết quả một run: `LoopResult` (AgentLoop) hoặc dict của workflow (vd {"run_id", "status", "output", "error"}).
RunOutput = LoopResult | dict[str, Any]


class RunEvent(BaseModel):
    seq: int
    type: Literal["run_started", "step", "progress", "run_finished", "run_failed"]
    ts: str
    data: dict[str, Any] = Field(default_factory=dict)


class RunRecord(BaseModel):
    run_id: str
    message: str
    identity: Identity
    inputs: dict[str, Any] = Field(default_factory=dict)
    status: RunStatus = "running"
    created_at: str
    result: RunOutput | None = None
    error: ErrorInfo | None = None


class Agent(Protocol):
    """Điểm cắm agent: nhận tin nhắn + danh tính (+ `inputs` phụ của kênh, vd `submitted_at`), trả `RunOutput`.

    Workflow báo lỗi nghiệp vụ trong dict (`{"error": {...}}`) → run `failed`; ném exception cũng → `failed`.
    """

    def run(
        self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict[str, Any]
    ) -> RunOutput: ...


def _error_info(error: Any) -> ErrorInfo:
    """Lỗi do workflow trả (dict theo `ErrorInfo` hoặc giá trị bất kỳ) → `ErrorInfo`."""
    if isinstance(error, dict):
        try:
            return ErrorInfo.model_validate(error)
        except ValueError:
            pass
    return ErrorInfo(code="internal", message=str(error))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class EventBus:
    """Hàng sự kiện theo run_id, an toàn đa luồng; người đọc chờ được sự kiện mới.

    Dữ liệu sự kiện đi thẳng ra SSE nên được che (`redact`) khi publish; kết quả đầy đủ ở `GET /runs/{id}`.
    Run bị `drop` (evict) khi còn người nghe thì coi như đã đóng, không ném lỗi.
    """

    def __init__(self) -> None:
        self._events: dict[str, list[RunEvent]] = {}
        self._closed: set[str] = set()
        self._cond = threading.Condition()

    def open(self, run_id: str) -> None:
        with self._cond:
            self._events[run_id] = []

    def publish(self, run_id: str, type_: str, data: dict[str, Any], *, close: bool = False) -> None:
        with self._cond:
            events = self._events[run_id]
            events.append(RunEvent(seq=len(events), type=type_, ts=_now(), data=redact(data)))
            if close:
                self._closed.add(run_id)
            self._cond.notify_all()

    def wait(self, run_id: str, after: int, timeout: float) -> tuple[list[RunEvent], bool]:
        """Các sự kiện có seq ≥ `after` (chờ tối đa `timeout` giây), kèm cờ run đã đóng."""
        with self._cond:
            self._cond.wait_for(
                lambda: run_id not in self._events or len(self._events[run_id]) > after or run_id in self._closed,
                timeout=timeout,
            )
            if run_id not in self._events:
                return [], True
            return list(self._events[run_id][after:]), run_id in self._closed

    def drop(self, run_id: str) -> None:
        with self._cond:
            self._events.pop(run_id, None)
            self._closed.discard(run_id)
            self._cond.notify_all()  # đánh thức người đang nghe run này để họ kết thúc stream

    def history(self, run_id: str) -> list[RunEvent]:
        with self._cond:
            return list(self._events.get(run_id, []))


class BusTracer:
    """Tracer đẩy mỗi span của agent loop lên event bus (SSE). Có thể ghép thêm tracer JSONL (#15)."""

    def __init__(self, bus: EventBus, run_id: str, inner: Tracer | None = None):
        self.bus, self.run_id, self.inner = bus, run_id, inner

    def span(self, **record: Any) -> None:
        if self.inner is not None:
            self.inner.span(**record)
        self.bus.publish(self.run_id, "step", record)

    def progress(self, **record: Any) -> None:
        """Bước đang chạy, chỉ phát lên SSE cho chủ run; không ghi JSONL."""
        self.bus.publish(self.run_id, "progress", record)


class RunService:
    """`allow_echo`: cho phép chạy echo agent khi không truyền `agent` (chỉ dev); tắt thì báo lỗi ngay.

    `max_runs`: số run giữ trong bộ nhớ; vượt thì bỏ run đã xong cũ nhất (run đang chạy không bị bỏ).
    `max_workers`: số run chạy đồng thời; run thừa xếp hàng trong pool.
    """

    def __init__(
        self,
        agent: Agent | None = None,
        *,
        background: bool = True,
        allow_echo: bool = False,
        max_runs: int = 200,
        max_workers: int = 4,
        trace_dir: Path | str | None = None,
        write_trace: bool = True,
    ):
        if agent is None and not allow_echo:
            raise ValueError("Chưa cắm agent cho RunService; echo agent chỉ dùng khi bật chế độ dev.")
        self.agent = agent or build_echo_agent()
        self.bus = EventBus()
        self.background = background
        self.max_runs = max_runs
        self.trace_dir = trace_dir
        self.write_trace = write_trace
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="run") if background else None
        self._runs: dict[str, RunRecord] = {}
        self._lock = threading.Lock()

    def _evict(self) -> None:
        """Gọi khi đang giữ `_lock`. dict giữ thứ tự chèn nên run đầu tiên là cũ nhất."""
        overflow = len(self._runs) - self.max_runs
        for run_id in [rid for rid, r in self._runs.items() if r.status != "running"][: max(overflow, 0)]:
            del self._runs[run_id]
            self.bus.drop(run_id)

    def start_run(self, message: str, identity: Identity, inputs: dict[str, Any] | None = None) -> str:
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        record = RunRecord(run_id=run_id, message=message, identity=identity, inputs=inputs or {}, created_at=_now())
        with self._lock:
            self._runs[run_id] = record
            self._evict()
        self.bus.open(run_id)
        self.bus.publish(run_id, "run_started", {"message": message, "identity": identity.model_dump()})
        if self._pool is not None:
            self._pool.submit(self._execute, record)
        else:
            self._execute(record)
        return run_id

    def _execute(self, record: RunRecord) -> None:
        inner = (
            JsonlTracer(
                run_id=record.run_id,
                root=self.trace_dir,
                user_id=record.identity.user_id,
                role=record.identity.role,
                department=record.identity.department,
            )
            if self.write_trace
            else None
        )
        tracer = BusTracer(self.bus, record.run_id, inner=inner)
        try:
            with audit.via_context("assistant"):  # mọi dòng audit của lượt chạy này do trợ lý thực hiện
                result = self.agent.run(
                    record.message, identity=record.identity, run_id=record.run_id, tracer=tracer, inputs=record.inputs
                )
        except Exception as e:  # lỗi của agent không được làm treo stream
            record.status, record.error = "failed", ErrorInfo(code="internal", message=f"{type(e).__name__}: {e}")
            tracer.span(
                kind="error",
                name="run.error",
                agent="orchestrator",
                input={"message": record.message},
                output={"error": record.error.model_dump()},
            )
            self.bus.publish(record.run_id, "run_failed", {"error": record.error.model_dump()}, close=True)
            return
        record.result = result
        data = result if isinstance(result, dict) else result.model_dump(mode="json")
        if isinstance(result, dict) and result.get("error"):
            record.status, record.error = "failed", _error_info(result["error"])
            self.bus.publish(
                record.run_id, "run_failed", {"error": record.error.model_dump(), "result": data}, close=True
            )
            return
        record.status = "finished"
        self.bus.publish(record.run_id, "run_finished", data, close=True)

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock:
            return self._runs.get(run_id)

    def events(self, run_id: str, after: int = 0, timeout: float = 15.0) -> Iterator[list[RunEvent]]:
        """Lô sự kiện mới cho tới khi run đóng; lô rỗng = heartbeat sau `timeout` giây."""
        while True:
            batch, closed = self.bus.wait(run_id, after, timeout)
            after += len(batch)
            yield batch
            if closed and not self.bus.history(run_id)[after:]:
                return

    def close(self) -> None:
        """Chờ các run đang chạy rồi đóng agent nếu có `close()` (vd workflow giữ DB); gọi ở lifespan của app."""
        if self._pool is not None:
            self._pool.shutdown(wait=True)
        close = getattr(self.agent, "close", None)
        if callable(close):
            close()


# ---------------------------------------------------------------------------
# Agent mặc định cho Phase 1 khi chưa có agent HR: AgentLoop + LLM giả (echo)
# ---------------------------------------------------------------------------


class _EchoLLM:
    """LLM giả, có trạng thái theo lịch sử: vòng 1 gọi tool `count_words`, vòng 2 trả lời từ kết quả."""

    def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        task = next(m.content or "" for m in messages if m.role == "user")
        tool_msg = next((m for m in messages if m.role == "tool"), None)
        if tool_msg is None:
            return LLMResponse(
                tool_calls=[ToolCall(id="call_echo_1", name="count_words", args={"text": task})],
                usage=Usage(tokens_in=len(task), tokens_out=8),
                model="echo",
            )
        result = ToolResult.model_validate_json(tool_msg.content or "{}")
        words = result.data["words"] if result.data else 0
        return LLMResponse(
            content=f"[echo agent] Đã nhận yêu cầu: “{task}” ({words} từ).",
            usage=Usage(tokens_in=len(task) + 20, tokens_out=12),
            model="echo",
        )


class _EchoTool:
    name = "count_words"
    side_effect = False


class _EchoRegistry:
    """Registry tối thiểu theo Protocol `core.loop.ToolRegistry` (khỏi dựng `ToolRegistry` thật cho demo)."""

    _schema = {
        "type": "function",
        "function": {
            "name": "count_words",
            "description": "Count the words in a text.",
            "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        },
    }

    def get(self, name: str) -> _EchoTool | None:
        return _EchoTool() if name == "count_words" else None

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]:
        return [self._schema] if "count_words" in allowlist else []

    def execute(
        self,
        tool_name: str,
        identity: Identity,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
    ) -> ToolResult:
        text = str((inputs or {}).get("text", ""))
        return ToolResult(tool_name=tool_name, status="ok", data={"words": len(text.split())})


class LoopAgent:
    """Bọc một AgentLoop thành `Agent`; `inputs` của kênh đi vào `constraints` của loop."""

    def __init__(self, llm: Any, registry: Any, config: LoopConfig, **loop_kwargs: Any):
        self.llm, self.registry, self.config, self.loop_kwargs = llm, registry, config, loop_kwargs

    def run(
        self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict[str, Any]
    ) -> LoopResult:
        loop = AgentLoop(self.llm, self.registry, self.config, tracer=tracer, **self.loop_kwargs)
        return loop.run(message, constraints=inputs or None, identity=identity, run_id=run_id)


class WorkflowAgent:
    """Bọc workflow kiểu `HRWorkflow.review(identity, message, submitted_at, run_id=...) -> dict` thành `Agent`.

    `submitted_at` lấy từ `inputs` (ISO, có múi giờ), mặc định là lúc nhận run theo giờ VN.
    Workflow tự ghi trace JSONL; span lên SSE chỉ có `status`/`error`, không kèm dữ liệu nhân viên —
    kết quả đầy đủ xem ở `GET /runs/{id}`.
    """

    def __init__(self, workflow: Any, *, name: str = "workflow"):
        self.workflow, self.name = workflow, name

    def run(
        self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        submitted_at = inputs.get("submitted_at") or datetime.now(VN_TZ).isoformat()
        result = self.workflow.review(identity.model_dump(), message, submitted_at, run_id=run_id)
        summary = {"status": result.get("status"), "error": result.get("error")}
        tracer.span(run_id=run_id, kind="node", name=f"{self.name}.review", output=summary)
        return result

    def close(self) -> None:
        close = getattr(self.workflow, "close", None)
        if callable(close):
            close()


def build_echo_agent() -> LoopAgent:
    return LoopAgent(_EchoLLM(), _EchoRegistry(), LoopConfig(agent="echo", allowed_tools=frozenset({"count_words"})))
