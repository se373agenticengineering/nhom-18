"""Phần dùng chung cho handler phòng ban."""

from __future__ import annotations

import concurrent.futures
import contextvars
import inspect
import re
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from opsagent.assistant.delegate import wrap_untrusted
from opsagent.core import prompts
from opsagent.core.loop import AgentLoop, LoopConfig
from opsagent.core.schemas import ErrorInfo, Identity, Subtask, SubtaskResult
from opsagent.core.stop import Budget, StopReason
from opsagent.core.tools import ToolRegistry
from opsagent.graph.classify import current_date
from opsagent.graph.dispatch import current_run_id
from opsagent.policy import hooks


def handler_run_id(prefix: str, subtask_id: str, *, unique_per_subtask: bool = False) -> str:
    """Trả `run_id` gắn với phiên cha từ `dispatch` (hoặc sinh mới duy nhất nếu chạy độc lập)."""
    parent = current_run_id()
    if parent:
        return f"{parent}_{subtask_id}" if unique_per_subtask else parent
    return f"{prefix}_{subtask_id}_{uuid.uuid4().hex[:8]}"


def tool_failure(subtask: Subtask, department: str, error: dict[str, Any], fallback: str) -> SubtaskResult:
    """Đổi `{"error": ErrorInfo}` của tool MCP thành subtask `failed`; `fallback` dùng khi lỗi không có thông điệp."""
    return SubtaskResult(
        subtask_id=subtask.id,
        department=department,
        status="failed",
        summary=error.get("message", fallback),
        error=ErrorInfo(**error),
    )


# ---------------------------------------------------------------------------
# Agent phòng ban tự chọn tool (issue #238 E2). Dùng chung: phòng nào chuyển sang vòng lặp cũng đi qua đây.
# Hướng dẫn từng bước: docs/tach-demo-agent.md, mục "Chuyển sang agent tự chọn tool".
# ---------------------------------------------------------------------------

# Agent phòng ban phải xong trong giới hạn 60 giây của một việc con (graph/dispatch.py): ngân sách 45 giây,
# chừa thời gian cho đường dự phòng chạy lại bản cố định.
DEPT_BUDGET = Budget(max_steps=6, max_seconds=45.0, max_tokens=100_000)
DEPT_EFFORT = "medium"
_UNTRUSTED_RE = re.compile(r"<\s*/?\s*untrusted_data\s*>", re.IGNORECASE)
# Trường chữ do con người hoặc tài liệu nhập (tên hàng, ghi chú...) có thể chứa câu lệnh: bọc khi đưa cho model.
UNTRUSTED_KEYS = frozenset({"name", "note", "notes", "title", "description", "reason", "memo"})


# Câu của người dùng ở lượt hiện tại, do orchestrator (chế độ agent) đặt trước khi giao việc. Việc con chỉ có
# `action` và `inputs`, nên agent phòng ban đọc thêm câu này để biết cần tra gì ngoài action được giao.
ACTIVE_USER_MESSAGE: contextvars.ContextVar[str] = contextvars.ContextVar("opsagent_active_user_message", default="")


class ToolFailed(Exception):
    """Tool trả lỗi nghiệp vụ (`{"error": ...}`): registry đổi thành `ToolResult` lỗi cho model đọc."""

    def __init__(self, error: dict[str, Any]) -> None:
        super().__init__(str(error.get("message") or "tool error"))
        self.error = error


def model_view(data: Any) -> Any:
    """Bản dữ liệu đưa cho model: chuỗi ở trường tên/ghi chú bọc `<untrusted_data>`; số và mã giữ nguyên."""
    if isinstance(data, dict):
        return {
            k: wrap_untrusted(v) if k in UNTRUSTED_KEYS and isinstance(v, str) else model_view(v)
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [model_view(v) for v in data]
    return data


@dataclass
class ToolRecord:
    tool: str
    args: dict[str, Any]
    data: Any  # dữ liệu gốc từ tool, chưa bọc: nguồn cho `SubtaskResult.output` và kiểm số


class Recorder:
    """Ghi kết quả gốc của từng lần gọi thành công; hàm tool dùng `recorder.run(...)` để trả bản cho model."""

    def __init__(self) -> None:
        self.records: list[ToolRecord] = []

    def run(self, tool: str, args: dict[str, Any], fn: Callable[[], Any]) -> Any:
        raw = fn()
        if isinstance(raw, dict) and raw.get("error"):
            raise ToolFailed(raw["error"])
        self.records.append(ToolRecord(tool, {k: v for k, v in args.items() if v is not None}, raw))
        return model_view(raw)


@dataclass(frozen=True)
class ToolSpec:
    """Một tool của agent phòng ban. `func(identity, ...)` phải có chữ ký có kiểu (registry sinh schema từ đó)."""

    name: str  # đúng tên trong `tools:` của agent.yaml, ví dụ `inventory_mcp.get_stock`
    func: Callable[..., Any]
    description: str
    side_effect: bool = False  # tool ghi không bao giờ tự thử lại
    timeout: float = 10.0


class DeadlineLLM:
    """Bọc LLM để mỗi lượt gọi không vượt quá thời gian còn lại của ngân sách: quá hạn thì ném `TimeoutError`.

    Lý do: `AgentLoop` chỉ kiểm ngân sách giữa các bước, còn một lượt LLM chậm có thể kéo quá 60 giây của việc con.
    Luồng bị bỏ lại vẫn chạy nốt nhưng chỉ đọc phản hồi, không ghi gì.
    """

    def __init__(self, llm: Any, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.llm, self.clock = llm, clock
        self.deadline = clock() + seconds
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="dept-llm")
        try:
            params = inspect.signature(llm.generate).parameters
            self._effort = "effort" in params or any(p.kind is p.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            self._effort = False

    def generate(self, messages: list[Any], tools: list[dict[str, Any]] | None = None, effort: str | None = None):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise TimeoutError("department agent budget exhausted before the model call")
        kwargs: dict[str, Any] = {"tools": tools}
        if effort is not None and self._effort:
            kwargs["effort"] = effort
        future = self._pool.submit(self.llm.generate, messages, **kwargs)
        try:
            return future.result(timeout=remaining)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise TimeoutError("department agent model call exceeded the time budget") from exc

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


@dataclass
class DeptLoopOutcome:
    answer: str | None
    stop_reason: StopReason
    records: list[ToolRecord] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Có câu trả lời qua kiểm và ít nhất một tool đã chạy: đủ để dùng thay cho bản cố định."""
        return self.stop_reason is StopReason.DONE and bool(self.answer) and bool(self.records)


def strip_untrusted(text: str) -> str:
    return _UNTRUSTED_RE.sub("", text or "").strip()


def run_dept_loop(
    dept: str,
    llm: Any,
    tools: Sequence[ToolSpec],
    recorder: Recorder,
    task: str,
    identity: Identity,
    *,
    run_id: str,
    agents_dir: Path | str | None = None,
    audit_path: Path | str | None = None,
    policy_hook: Any = None,
    budget: Budget = DEPT_BUDGET,
    effort: str = DEPT_EFFORT,
    today: date | None = None,
) -> DeptLoopOutcome:
    """Chạy một `AgentLoop` cho phòng `dept` với đúng `tools` (đã nằm trong allowlist của agent.yaml).

    Prompt đọc bằng `load_prompt(dept)`; registry kiểm allowlist agent.yaml và quyền tầng 2 trên danh tính gốc; model
    không thấy `identity`. Mọi lỗi của LLM hoặc ngân sách trả về `ok=False` để người gọi dùng đường dự phòng.
    """
    root = agents_dir or prompts.AGENTS_DIR
    hook = policy_hook or hooks.registry_policy_hook(run_id, audit_path=audit_path)
    registry = ToolRegistry(agents_dir=root, policy_hook=hook)
    for spec in tools:
        registry.register(
            spec.func,
            name=spec.name,
            description=spec.description,
            timeout=spec.timeout,
            max_retries=0,
            side_effect=spec.side_effect,
        )
    system = prompts.load_prompt(dept, agents_dir=Path(root) if agents_dir else None)
    msgs = prompts.build_messages(system, identity, today or current_date(), task)
    guard = DeadlineLLM(llm, budget.max_seconds or 45.0)
    loop = AgentLoop(
        guard,
        registry,
        LoopConfig(
            agent=dept,
            dept=dept,
            system_prompt=msgs[0].content,
            allowed_tools=frozenset(spec.name for spec in tools),
            budget=budget,
            effort=effort,
            max_answer_fixes=1,
        ),
    )
    try:
        res = loop.run(task, identity=identity, run_id=run_id, messages=msgs[1:])
    except Exception:  # noqa: BLE001 - mọi lỗi của vòng lặp: dùng đường dự phòng, không làm hỏng cả việc con
        return DeptLoopOutcome(None, StopReason.ERROR, list(recorder.records))
    finally:
        guard.close()
    answer = strip_untrusted(res.answer) if res.answer else None
    return DeptLoopOutcome(answer, res.stop_reason, list(recorder.records))
