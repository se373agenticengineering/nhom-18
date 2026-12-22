"""Agent loop harness — vòng lặp 5 chặng, 5 điều kiện dừng và bàn giao (slide buổi 3).

    01 dựng context → 02 model đề xuất tool_calls → 03 harness parse/validate rồi gọi tool
    → 04 ghi kết quả (ToolMessage theo tool_call_id) → 05 xét dừng.

Chỉ chặng 02 là của model; bốn chặng còn lại là code ở file này.

Model dữ liệu (`Message`, `ToolCall`, `LLMResponse`, `ToolResult`, `Usage`, `Identity`) dùng chung
từ `core/schemas.py` (#14). Phần phụ thuộc vào module khác khai báo bằng `Protocol` ngay dưới đây, khớp
chữ ký thật: `LLMClient` ↔ `BaseLLMClient` (core/llm.py, #14), `ToolRegistry` ↔ `ToolRegistry`
(core/tools.py, #17), `Tracer` ↔ core/trace.py (#15). Cài đúng chữ ký là cắm được, không cần kế thừa.
"""

from __future__ import annotations

import inspect
import time
import traceback
import uuid
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, Field

from opsagent.core.grounding import unsourced_claims
from opsagent.core.schemas import (
    ErrorCode,
    ErrorInfo,
    Identity,
    LLMResponse,
    Message,
    ToolCall,
    ToolResult,
    ToolStatus,
    Usage,
)
from opsagent.core.stop import Budget, LoopDetector, StallDetector, StopReason, fingerprint
from opsagent.core.usage import CURRENT_AGENT

# ---------------------------------------------------------------------------
# Interface (Protocol) — khớp chữ ký thật của core/llm.py (#14) và core/tools.py (#17)
# ---------------------------------------------------------------------------


class LLMClient(Protocol):
    def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse: ...


class ToolInfo(Protocol):
    """Phần của `core.tools.Tool` mà harness cần đọc."""

    name: str
    side_effect: bool


class ToolRegistry(Protocol):
    def get(self, name: str) -> ToolInfo | None: ...

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]: ...

    def execute(
        self,
        tool_name: str,
        identity: Identity,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
    ) -> ToolResult: ...


class Tracer(Protocol):
    def span(self, **record: Any) -> None:
        """Ghi một span. Trường theo contracts §7: run_id, span_id, kind, name, agent,
        input, output, duration_ms, tokens_in, tokens_out, cost_usd; thêm step, stop_reason."""
        ...


class ContextManager(Protocol):
    """Quản lý context (core/context.py, #87): thu gọn `state.messages` khi quá ngưỡng hoặc xong một mốc việc."""

    def maybe_compact(self, state: LoopState) -> Any: ...


# Tên bước người dùng đọc; tool không có ở đây hiện chung là "Tra cứu dữ liệu".
_PROGRESS_TITLES = {
    "search_policy": "Tra quy định nội bộ",
    "propose_schedule": "Đề xuất lịch báo cáo",
}

_DEPT_LABELS = {
    "hr": "Nhân sự",
    "finance": "Kế toán",
    "ops": "Vận hành",
    "sales": "Kinh doanh",
    "marketing": "Marketing",
    "cs": "CSKH",
}

# Việc giao cho phòng ban và tool của agent phòng ban.
_ACTION_LABELS = {
    "review_leave": "Xét đơn nghỉ phép",
    "review_attendance": "Kiểm tra chấm công",
    "get_leave_balance": "Tra số dư phép",
    "list_approved_leave": "Xem lịch nghỉ đã duyệt",
    "get_shift_schedule": "Xem lịch ca",
    "get_payroll": "Tra bảng lương",
    "get_employee": "Tra hồ sơ nhân viên",
    "get_attendance": "Kiểm tra chấm công",
    "update_leave": "Cập nhật đơn nghỉ",
    "reconcile_invoice": "Đối chiếu hoá đơn",
    "lookup_invoice": "Tra hoá đơn",
    "get_supplier_info": "Tra nhà cung cấp",
    "list_payables_due": "Xem khoản phải trả đến hạn",
    "prepare_payment": "Lập đề nghị thanh toán",
    "get_stock": "Kiểm tra tồn kho",
    "list_stock": "Xem tồn kho",
    "list_below_min": "Xem hàng dưới mức tối thiểu",
    "create_stock_request": "Lập yêu cầu chuyển hàng",
    "list_stock_transfers": "Xem chuyến chuyển hàng",
    "get_sales_summary": "Tổng hợp doanh thu",
    "search_customer": "Tìm khách hàng",
    "preview_quote": "Xem trước báo giá",
    "generate_content_plan": "Lập lịch nội dung",
    "triage_inbox": "Phân loại hộp thư",
    "handle_email": "Xử lý email khách",
    "reply_followup": "Trả lời tiếp khách",
    "review_case": "Xem hồ sơ khiếu nại",
    "kb_search": "Tra quy định nội bộ",
}


def _progress_title(agent: str, name: str, args: Any) -> str:
    """Tên bước: giao cho ai, làm gì. `args` do model viết nên có thể sai kiểu."""
    if name == "delegate":
        tasks = args.get("subtasks") if isinstance(args, dict) else None
        parts = [
            f"Agent {_DEPT_LABELS.get(str(t.get('department')), 'phòng ban')} - "
            f"{_ACTION_LABELS.get(str(t.get('action')), 'Xử lý yêu cầu')}"
            for t in (tasks if isinstance(tasks, list) else [])
            if isinstance(t, dict)
        ]
        return "; ".join(parts) or "Giao việc cho phòng ban"
    label = _PROGRESS_TITLES.get(name) or _ACTION_LABELS.get(name.rsplit(".", 1)[-1], "Tra cứu dữ liệu")
    return f"Agent {_DEPT_LABELS[agent]} - {label}" if agent in _DEPT_LABELS else label


class NullTracer:
    def span(self, **record: Any) -> None:
        pass


# ---------------------------------------------------------------------------
# State, kết quả và bàn giao
# ---------------------------------------------------------------------------


class Observation(BaseModel):
    step: int
    call: ToolCall
    result: ToolResult
    executed: bool  # False = harness chặn trước khi gọi (tool lạ, args sai, bị từ chối)


@dataclass
class LoopState:
    """Trạng thái của một run; callback của caller (done/progress/check_constraints) đọc từ đây."""

    run_id: str
    task: str
    constraints: dict[str, Any]
    messages: list[Message] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)
    rejected_answers: list[tuple[str, list[str]]] = field(default_factory=list)
    step: int = 0
    usage: Usage = field(default_factory=Usage)

    def results(self, tool: str | None = None, status: ToolStatus | None = "ok") -> list[Any]:
        """`data` của các tool result đã thực thi, lọc theo tên tool và trạng thái."""
        return [
            o.result.data
            for o in self.observations
            if o.executed and (tool is None or o.call.name == tool) and (status is None or o.result.status == status)
        ]


class PendingAction(BaseModel):
    tool: str
    args: dict[str, Any]
    reason: str


class Handoff(BaseModel):
    """Bàn giao cho người: người nhận trả lời được trong 30 giây (slide trang 48)."""

    reason: StopReason
    progress: str  # đã làm tới đâu
    side_effects: list[str]  # hành động đã có tác dụng phụ
    # tool ghi trả `error` (timeout, exception): không chắc đã ghi hay chưa, người nhận phải kiểm lại
    uncertain_side_effects: list[str] = Field(default_factory=list)
    attempts: list[str]  # đã thử gì, vì sao hỏng
    question: str  # MỘT câu hỏi cụ thể
    pending_action: PendingAction | None = None  # needs_human: hành động đang chờ duyệt


class LoopResult(BaseModel):
    run_id: str
    stop_reason: StopReason
    answer: str | None = None
    handoff: Handoff | None = None
    steps: int
    usage: Usage
    # câu trả lời bị validator chặn (kèm lý do); caller dùng để biết vì sao một run dừng `stalled`
    rejected_answers: list[tuple[str, list[str]]] = Field(default_factory=list)


# Callback của caller
DonePredicate = Callable[[LoopState, str], bool | str]  # True / "lý do chưa xong"
ProgressFn = Callable[[LoopState], Hashable]
ConstraintCheck = Callable[[str, LoopState], list[str]]  # danh sách vi phạm
ApprovalGuard = Callable[[ToolCall, LoopState], str | None]  # lý do cần duyệt, hoặc None


class LoopConfig(BaseModel):
    agent: str = "agent"
    dept: str | None = None  # phòng ban của agent, truyền cho registry; None = phòng ban của người gọi
    system_prompt: str = ""
    allowed_tools: frozenset[str]  # allowlist từ agents/<dept>/agent.yaml
    budget: Budget = Field(default_factory=Budget)
    loop_window: int = 6
    loop_repeat_k: int = 2
    poll_tools: frozenset[str] = frozenset()
    approval_tools: frozenset[str] = frozenset()  # tool luôn dừng needs_human trước khi chạy
    stall_n: int = 4
    max_answer_fixes: int = 2  # số lần được sửa câu trả lời bị validator chặn
    max_tool_retries: int = 2  # số lần gọi lại cùng (tool, args) sau lỗi retryable mà không tính là lặp
    raise_errors: bool = False  # True (khi test / debug): ném lại lỗi ngoài dự kiến thay vì dừng `error`
    effort: str | None = None  # mức suy luận gửi cho LLM; None = không truyền (LLM giả/cũ không có tham số này)


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


# Chuỗi gửi cho model viết tiếng Anh để tiết kiệm token; chuỗi gửi cho người dùng (handoff) giữ tiếng Việt.
_FIX_HINT = "Only use figures that appear in tool results; if data is missing, call a tool or say it is not available."


def _retryable(result: ToolResult) -> bool:
    """Lỗi tạm thời (timeout, mất mạng): `ErrorInfo.retryable` theo contracts §3."""
    return result.error is not None and result.error.retryable


class _Stop(Exception):
    def __init__(self, reason: StopReason, question: str, pending: PendingAction | None = None):
        self.reason, self.question, self.pending = reason, question, pending


class AgentLoop:
    def __init__(
        self,
        llm: LLMClient,
        registry: ToolRegistry,
        config: LoopConfig,
        *,
        done: DonePredicate | None = None,
        progress: ProgressFn | None = None,
        check_constraints: ConstraintCheck | None = None,
        needs_approval: ApprovalGuard | None = None,
        grounding_sources: Callable[[LoopState], list[Any]] | None = None,
        tracer: Tracer | None = None,
        context: ContextManager | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """
        done: tiêu chí hoàn thành kiểm bằng code, chạy khi model đưa câu trả lời.
              Không truyền thì câu trả lời qua được validator là coi như xong.
        progress: đại lượng tiến triển của bài toán (vd số ràng buộc đã thoả); None = tắt kiểm bế tắc.
        check_constraints: kiểm câu trả lời với `constraints` trước khi trả lời.
        needs_approval: kiểm quyền / hạn mức trước khi thực thi tool (check 0).
        grounding_sources: nguồn bổ sung cho kiểm số trong câu trả lời, ngoài task, ràng buộc và kết quả tool
              (ví dụ kết quả đầy đủ trước khi rút gọn, ngày hiện tại, các lượt trước).
        """
        self.llm, self.registry, self.cfg = llm, registry, config
        self.done, self.progress = done, progress
        self.check_constraints, self.needs_approval = check_constraints, needs_approval
        self.grounding_sources = grounding_sources
        self._effort_ok = True  # chuyển False khi LLM không nhận tham số `effort`
        self.tracer = tracer or NullTracer()
        self.context = context
        self.clock = clock

    # -- 01 dựng context ------------------------------------------------------

    def _context(self, state: LoopState) -> list[Message]:
        """Ràng buộc đặt ở chỗ cố định ngay sau system prompt, không trôi theo lịch sử."""
        head = self.cfg.system_prompt
        if state.constraints:
            head += f"\n\nRequest constraints (must hold before answering): {state.constraints}"
        return [Message(role="system", content=head.strip()), *state.messages]

    def _compact(self, state: LoopState, span: dict[str, Any]) -> None:
        """Compaction hỏng thì giữ nguyên context và chạy tiếp; compactor chỉ gán `state.messages` ở bước cuối."""
        if self.context is None:
            return
        try:
            if self.context.maybe_compact(state) is not None:
                span["compacted"] = True
        except Exception as e:
            span["compaction_error"] = f"{type(e).__name__}: {e}"

    def _generate(self, state: LoopState) -> LLMResponse:
        """Gọi LLM; chỉ truyền `effort` khi cấu hình có và LLM nhận (client giả/cũ không có tham số này)."""
        messages, tools = self._context(state), self._tool_schemas()
        if self.cfg.effort is not None and self._effort_ok:
            try:
                params = inspect.signature(self.llm.generate).parameters
            except (TypeError, ValueError):
                params = {}
            takes = "effort" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            if takes:
                try:
                    return self.llm.generate(messages, tools=tools, effort=self.cfg.effort)  # type: ignore[call-arg]
                except TypeError as e:
                    if "effort" not in str(e):  # lỗi khác không liên quan tới tham số
                        raise
            self._effort_ok = False
        return self.llm.generate(messages, tools=tools)

    def _tool_schemas(self) -> list[dict[str, Any]]:
        return self.registry.get_schemas_for_agent(sorted(self.cfg.allowed_tools))

    # -- 03 parse / validate / gọi tool --------------------------------------

    def _progress(self, key: str, title: str, status: str, detail: str = "") -> None:
        """Tiến độ cho giao diện khi đang chạy. Chỉ tracer có `progress` nhận; không ghi vào trace."""
        emit = getattr(self.tracer, "progress", None)
        if callable(emit):
            emit(progress=key, title=title, status=status, summary=detail)

    def _execute(self, call: ToolCall, state: LoopState, identity: Identity | None) -> Observation:
        def blocked(status: ToolStatus, code: ErrorCode, hint: str) -> Observation:
            result = ToolResult(tool_name=call.name, status=status, hint=hint, error=ErrorInfo(code=code, message=hint))
            return Observation(step=state.step, call=call, result=result, executed=False)

        if call.name not in self.cfg.allowed_tools or self.registry.get(call.name) is None:
            allowed = ", ".join(sorted(self.cfg.allowed_tools))
            return blocked(
                "denied", "policy_denied", f"Tool '{call.name}' is not in the allowlist. Allowed tools: {allowed}"
            )
        if "identity" in call.args:
            return blocked(
                "invalid_param",
                "validation_failed",
                "Do not pass 'identity'; the harness attaches the caller identity.",
            )
        # registry (#17) tự validate args theo chữ ký tool, kiểm quyền, timeout và retry
        try:
            result = self.registry.execute(
                call.name,
                identity,
                inputs=call.args,
                agent_dept=self.cfg.dept,
                allowlist=sorted(self.cfg.allowed_tools),
            )
        except Exception as e:  # tool không được ném lỗi thô vào context
            msg = f"{type(e).__name__}: {e}"
            result = ToolResult(
                tool_name=call.name, status="error", hint=msg, error=ErrorInfo(code="internal", message=msg)
            )
        return Observation(step=state.step, call=call, result=result, executed=True)

    def _retry_allowed(self, call: ToolCall, state: LoopState) -> bool:
        """Gọi lại cùng (tool, args) được miễn kiểm lặp khi các lần trước liền đó đều trả
        `error` có `retryable=True`, tối đa `max_tool_retries` lần."""
        fp = fingerprint(call.name, call.args)
        retries = 0
        for o in reversed(state.observations):
            if not o.executed or fingerprint(o.call.name, o.call.args) != fp:
                continue
            if o.result.status != "error" or not _retryable(o.result):
                break
            retries += 1
        return 0 < retries <= self.cfg.max_tool_retries

    def _check_approvals(self, calls: list[ToolCall], state: LoopState) -> None:
        """Check 0: quyền / cần người duyệt, xét cho CẢ lượt trước khi chạy tool nào.

        Nếu một call trong lượt cần duyệt thì không call nào được chạy, để lúc dừng không có
        tool nào đã có tác dụng phụ còn lịch sử thì thiếu ToolMessage của các call sau.
        Call bị chặn vì allowlist hay args sai thì để `_execute` trả lỗi cho model như thường.
        """
        for call in calls:
            if call.name not in self.cfg.allowed_tools or self.registry.get(call.name) is None:
                continue
            reason = "tool yêu cầu người duyệt" if call.name in self.cfg.approval_tools else None
            if reason is None and self.needs_approval is not None:
                reason = self.needs_approval(call, state)
            if reason:
                raise _Stop(
                    StopReason.NEEDS_HUMAN,
                    f"Anh/chị có duyệt cho gọi {call.name}({call.args}) không? Lý do cần duyệt: {reason}.",
                    PendingAction(tool=call.name, args=call.args, reason=reason),
                )

    # -- validator câu trả lời -----------------------------------------------

    def _check_answer(self, answer: str, state: LoopState) -> list[str]:
        if not answer.strip():
            return ["empty answer"]
        issues: list[str] = []
        sources = [state.task, state.constraints, *state.results(status=None)]
        if self.grounding_sources is not None:
            sources += self.grounding_sources(state)
        bad = unsourced_claims(answer, sources)
        if bad:
            issues.append("not found in any tool result: " + ", ".join(f"'{c.text}'" for c in bad))
        if self.check_constraints is not None:
            issues += [f"constraint violated: {v}" for v in self.check_constraints(answer, state)]
        if not issues and self.done is not None:
            verdict = self.done(state, answer)
            if verdict is not True:
                issues.append(f"completion criteria not met: {verdict or 'predicate returned False'}")
        return issues

    # -- vòng lặp chính -------------------------------------------------------

    def run(
        self,
        task: str,
        *,
        constraints: dict[str, Any] | None = None,
        identity: Identity | None = None,
        run_id: str | None = None,
        messages: list[Message] | None = None,
    ) -> LoopResult:
        """`messages`: tin đứng trước tin mới (ngữ cảnh người dùng, tóm tắt, lịch sử) do `core.prompts` dựng, và tin
        cuối là tin mới của người dùng; không truyền thì chỉ có `task`."""
        state = LoopState(run_id=run_id or f"run_{uuid.uuid4().hex[:12]}", task=task, constraints=constraints or {})
        if messages:
            state.messages.extend(messages)
        else:
            state.messages.append(Message(role="user", content=task))
        loops = LoopDetector(self.cfg.loop_window, self.cfg.loop_repeat_k, self.cfg.poll_tools)
        stalls = StallDetector(self.cfg.stall_n)
        started = self.clock()

        while True:
            state.step += 1
            t0 = self.clock()
            span: dict[str, Any] = {"kind": "node", "name": "agent_loop.step", "step": state.step}
            stop: _Stop | None = None
            answer: str | None = None
            try:
                # 01 + 02: dựng context, model đề xuất
                self._compact(state, span)
                thinking = f"{self.cfg.agent}:{state.step}"
                self._progress(thinking, "Đang suy nghĩ", "running")
                agent_token = CURRENT_AGENT.set(self.cfg.agent)
                try:
                    turn = self._generate(state)
                finally:
                    CURRENT_AGENT.reset(agent_token)
                note = turn.content if turn.tool_calls else ""
                self._progress(thinking, "Suy luận" if note else "Đã nghĩ xong", "done", note or "")
                state.usage = state.usage.add(turn.usage)
                span.update(turn.usage.model_dump())
                span["model"] = getattr(self.llm, "model", None)
                span["provider"] = getattr(self.llm, "provider", None)
                # `provider_blocks` (khối thinking của Claude...) gắn lại nguyên vẹn để gửi kèm kết quả tool;
                # trường này không vào trace hay DB (exclude=True ở schema).
                state.messages.append(
                    Message(
                        role="assistant",
                        content=turn.content or "",
                        tool_calls=turn.tool_calls,
                        provider_blocks=getattr(turn, "provider_blocks", None),
                    )
                )

                if turn.tool_calls:
                    # 03 + 04: harness chạy tool, ghi ToolMessage theo tool_call_id
                    span["input"] = {"tool_calls": [c.model_dump() for c in turn.tool_calls]}
                    self._check_approvals(turn.tool_calls, state)
                    # 05 — check 2: lặp theo (tool, args), kiểm TRƯỚC khi chạy để lời gọi trùng
                    # (có thể là tool ghi) không thực thi lần nữa
                    for call in turn.tool_calls:
                        if loops.check(call.name, call.args, exempt=self._retry_allowed(call, state)):
                            raise _Stop(StopReason.LOOP, self._loop_question(call, state))
                    new_obs: list[Observation] = []
                    try:
                        for call in turn.tool_calls:
                            title = _progress_title(self.cfg.agent, call.name, call.args)
                            self._progress(call.id, title, "running")
                            obs = self._execute(call, state, identity)
                            self._progress(call.id, title, obs.result.status)
                            new_obs.append(obs)
                            state.observations.append(obs)
                            state.messages.append(
                                Message(
                                    role="tool",
                                    tool_call_id=call.id,
                                    name=call.name,
                                    content=obs.result.model_dump_json(exclude_none=True),
                                )
                            )
                    finally:
                        span["output"] = {
                            "observations": [
                                {
                                    "tool_call_id": o.call.id,
                                    "tool": o.call.name,
                                    "status": o.result.status,
                                    "executed": o.executed,
                                    "hint": o.result.hint,
                                }
                                for o in new_obs
                            ]
                        }
                else:
                    # 05 — check 1: tiêu chí hoàn thành, không tin model tự tuyên bố
                    candidate = turn.content or ""
                    span["output"] = {"answer": candidate}
                    issues = self._check_answer(candidate, state)
                    if not issues:
                        answer = candidate
                        raise _Stop(StopReason.DONE, "")
                    state.rejected_answers.append((candidate, issues))
                    span["output"]["rejected"] = issues
                    if len(state.rejected_answers) > self.cfg.max_answer_fixes:
                        # sửa mãi không qua validator là bế tắc, không phải dừng bình thường
                        raise _Stop(StopReason.STALLED, self._answer_question(issues))
                    state.messages.append(
                        Message(
                            role="user",
                            content=f"[harness] Answer rejected: {'; '.join(issues)}. {_FIX_HINT}",
                        )
                    )

                # 05 — check 3: bế tắc
                if self.progress is not None and stalls.check(self.progress(state)):
                    raise _Stop(StopReason.STALLED, self._stall_question(state))
                # 05 — check 4: ngân sách, kiểm cuối cùng
                hit = self.cfg.budget.exceeded(state.step, state.usage, self.clock() - started)
                if hit:
                    raise _Stop(
                        StopReason.BUDGET_EXHAUSTED,
                        f"Đã chạm trần {hit}. Anh/chị cho chạy thêm, hay dùng kết quả dở dang ở trên?",
                    )
            except _Stop as s:
                stop = s
                span["stop_reason"] = s.reason.value
            except Exception as e:  # lỗi LLM (timeout, 429…) hay callback của caller: vẫn kết thúc có trace và bàn giao
                if self.cfg.raise_errors:
                    raise
                span["error"] = f"{type(e).__name__}: {e}"
                # giữ traceback để bug trong chính harness không bị che thành một `error` chung chung
                span["traceback"] = traceback.format_exc(limit=8)
                stop = _Stop(
                    StopReason.ERROR,
                    f"Agent gặp lỗi ({type(e).__name__}: {e}). Anh/chị cho thử lại, hay dừng yêu cầu này?",
                )
                span["stop_reason"] = stop.reason.value

            span["duration_ms"] = int((self.clock() - t0) * 1000)
            self._trace(state, span)
            if stop is not None:
                return self._finish(state, stop, answer)

    # -- kết thúc và bàn giao -------------------------------------------------

    def _trace(self, state: LoopState, span: dict[str, Any]) -> None:
        self.tracer.span(run_id=state.run_id, span_id=uuid.uuid4().hex[:16], agent=self.cfg.agent, **span)

    def _finish(self, state: LoopState, stop: _Stop, answer: str | None) -> LoopResult:
        handoff = None if stop.reason is StopReason.DONE else self._handoff(state, stop)
        result = LoopResult(
            run_id=state.run_id,
            stop_reason=stop.reason,
            answer=answer,
            handoff=handoff,
            steps=state.step,
            usage=state.usage.model_copy(),
            rejected_answers=list(state.rejected_answers),
        )
        self._trace(
            state,
            {
                "kind": "node",
                "name": "agent_loop.end",
                "stop_reason": stop.reason.value,
                "output": {"answer": answer, "handoff": handoff.model_dump(mode="json") if handoff else None},
                "steps": state.step,
                **state.usage.model_dump(),
            },
        )
        return result

    def _handoff(self, state: LoopState, stop: _Stop) -> Handoff:
        executed = [o for o in state.observations if o.executed]
        ok = [o for o in executed if o.result.status == "ok"]
        progress = f"Đã chạy {state.step} vòng, gọi {len(executed)} tool ({len(ok)} thành công)."
        if ok:
            progress += " Đã có dữ liệu từ: " + ", ".join(dict.fromkeys(o.call.name for o in ok)) + "."
        writes = [o for o in executed if (tool := self.registry.get(o.call.name)) is not None and tool.side_effect]
        side_effects = [f"{o.call.name}({o.call.args}) → {o.result.status}" for o in writes if o.result.status == "ok"]
        uncertain = [
            f"{o.call.name}({o.call.args}) → error, có thể đã ghi" + (f": {o.result.hint}" if o.result.hint else "")
            for o in writes
            if o.result.status == "error"
        ]
        attempts = [
            f"V{o.step} {o.call.name}({o.call.args}) → {o.result.status}"
            + (f": {o.result.hint}" if o.result.hint else "")
            for o in state.observations
            if o.result.status != "ok"
        ]
        attempts += [f"câu trả lời bị chặn ({'; '.join(issues)})" for _, issues in state.rejected_answers]
        return Handoff(
            reason=stop.reason,
            progress=progress,
            side_effects=side_effects,
            uncertain_side_effects=uncertain,
            attempts=attempts,
            question=stop.question,
            pending_action=stop.pending,
        )

    @staticmethod
    def _loop_question(call: ToolCall, state: LoopState) -> str:
        last = next((o.result for o in reversed(state.observations) if o.call.name == call.name), None)
        why = f" (kết quả: {last.status}{', ' + last.hint if last and last.hint else ''})" if last else ""
        return (
            f"Agent gọi lặp {call.name}({call.args}){why}. "
            f"Anh/chị cho biết giá trị đúng cho tham số của {call.name}, hay dừng yêu cầu này?"
        )

    @staticmethod
    def _stall_question(state: LoopState) -> str:
        last_fail = next((o for o in reversed(state.observations) if o.result.status != "ok"), None)
        if last_fail is not None:
            return (
                f"Nhiều vòng liền không tiến triển; lỗi gần nhất là {last_fail.call.name} → "
                f"{last_fail.result.status}{': ' + last_fail.result.hint if last_fail.result.hint else ''}. "
                "Anh/chị bổ sung thông tin này, hay nới ràng buộc nào?"
            )
        return f"Nhiều vòng liền không tiến triển với ràng buộc {state.constraints}. Anh/chị muốn nới ràng buộc nào?"

    @staticmethod
    def _answer_question(issues: list[str]) -> str:
        return (
            f"Agent chưa đưa được câu trả lời hợp lệ sau nhiều lần sửa ({issues[0]}). "
            "Anh/chị cung cấp số liệu đó, hay chấp nhận câu trả lời không có phần này?"
        )
