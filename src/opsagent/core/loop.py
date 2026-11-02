"""Agent loop harness — vòng lặp 5 chặng, 5 điều kiện dừng và bàn giao (slide buổi 3).

    01 dựng context → 02 model đề xuất tool_calls → 03 harness parse/validate rồi gọi tool
    → 04 ghi kết quả (ToolMessage theo tool_call_id) → 05 xét dừng.

Chỉ chặng 02 là của model; bốn chặng còn lại là code ở file này.

Interface tối thiểu với các module của người khác được khai báo bằng `Protocol` ngay dưới đây:
`LLMClient` (core/llm.py, #14), `ToolRegistry` (tool registry, Core E), `Tracer` (core/trace.py, #15).
Module nào cài đúng chữ ký là cắm được, không cần kế thừa.
"""

from __future__ import annotations

import time
import traceback
import uuid
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError

from opsagent.core.grounding import unsourced_claims
from opsagent.core.stop import Budget, LoopDetector, StallDetector, StopReason, Usage, fingerprint

# ---------------------------------------------------------------------------
# Dữ liệu trao đổi với model và tool
# ---------------------------------------------------------------------------


class ToolCall(BaseModel):
    """Tool call là dữ liệu: harness quyết định có chạy hay không."""

    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)  # role=assistant
    tool_call_id: str | None = None  # role=tool, khớp ToolCall.id
    name: str | None = None  # role=tool: tên tool


class AssistantTurn(BaseModel):
    """Một lượt trả lời của model: hoặc có tool_calls, hoặc là câu trả lời (`content`)."""

    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)


ToolStatus = Literal["ok", "no_data", "invalid_param", "denied", "error"]


class ToolResult(BaseModel):
    """Tool luôn trả trạng thái rõ ràng kèm `hint` chỉ đường đi tiếp (slide trang 63–65)."""

    status: ToolStatus
    data: Any = None
    hint: str | None = None
    retryable: bool = False  # lỗi tạm thời (timeout, 5xx): gọi lại cùng args là hợp lệ, không tính là lặp


class ToolSpec(BaseModel):
    """Mô tả một tool cho model và cho harness."""

    model_config = {"arbitrary_types_allowed": True}

    name: str
    description: str = ""
    args_model: type[BaseModel] | None = None  # schema Pydantic để validate args
    side_effect: bool = False  # ghi dữ liệu / gửi tin → ghi vào handoff
    requires_approval: bool = False  # luôn dừng needs_human trước khi chạy

    def json_schema(self) -> dict[str, Any]:
        params = self.args_model.model_json_schema() if self.args_model else {"type": "object"}
        return {"name": self.name, "description": self.description, "parameters": params}


class ToolContext(BaseModel):
    """Harness tự gắn danh tính; model không truyền được `identity` qua args."""

    run_id: str
    identity: Any = None


# ---------------------------------------------------------------------------
# Interface tối thiểu (Protocol) — khớp theo đây khi viết core/llm.py, tool registry, trace
# ---------------------------------------------------------------------------


class LLMClient(Protocol):
    def chat(self, messages: list[Message], tools: list[dict[str, Any]]) -> AssistantTurn: ...


class ToolRegistry(Protocol):
    def get(self, name: str) -> ToolSpec | None: ...

    def call(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult: ...


class Tracer(Protocol):
    def span(self, **record: Any) -> None:
        """Ghi một span. Trường theo contracts §7: run_id, span_id, kind, name, agent,
        input, output, duration_ms, tokens_in, tokens_out, cost_usd; thêm step, stop_reason."""
        ...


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


# Callback của caller
DonePredicate = Callable[[LoopState, str], bool | str]  # True / "lý do chưa xong"
ProgressFn = Callable[[LoopState], Hashable]
ConstraintCheck = Callable[[str, LoopState], list[str]]  # danh sách vi phạm
ApprovalGuard = Callable[[ToolCall, LoopState], str | None]  # lý do cần duyệt, hoặc None


class LoopConfig(BaseModel):
    agent: str = "agent"
    system_prompt: str = ""
    allowed_tools: frozenset[str]  # allowlist từ agents/<dept>/agent.yaml
    budget: Budget = Field(default_factory=Budget)
    loop_window: int = 6
    loop_repeat_k: int = 2
    poll_tools: frozenset[str] = frozenset()
    stall_n: int = 4
    max_answer_fixes: int = 2  # số lần được sửa câu trả lời bị validator chặn
    max_tool_retries: int = 2  # số lần gọi lại cùng (tool, args) sau lỗi retryable mà không tính là lặp
    raise_errors: bool = False  # True (khi test / debug): ném lại lỗi ngoài dự kiến thay vì dừng `error`


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


# Chuỗi gửi cho model viết tiếng Anh để tiết kiệm token; chuỗi gửi cho người dùng (handoff) giữ tiếng Việt.
_FIX_HINT = "Only use figures that appear in tool results; if data is missing, call a tool or say it is not available."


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
        tracer: Tracer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """
        done: tiêu chí hoàn thành kiểm bằng code, chạy khi model đưa câu trả lời.
              Không truyền thì câu trả lời qua được validator là coi như xong.
        progress: đại lượng tiến triển của bài toán (vd số ràng buộc đã thoả); None = tắt kiểm bế tắc.
        check_constraints: kiểm câu trả lời với `constraints` trước khi trả lời.
        needs_approval: kiểm quyền / hạn mức trước khi thực thi tool (check 0).
        """
        self.llm, self.registry, self.cfg = llm, registry, config
        self.done, self.progress = done, progress
        self.check_constraints, self.needs_approval = check_constraints, needs_approval
        self.tracer = tracer or NullTracer()
        self.clock = clock

    # -- 01 dựng context ------------------------------------------------------

    def _context(self, state: LoopState) -> list[Message]:
        """Ràng buộc đặt ở chỗ cố định ngay sau system prompt, không trôi theo lịch sử."""
        head = self.cfg.system_prompt
        if state.constraints:
            head += f"\n\nRequest constraints (must hold before answering): {state.constraints}"
        return [Message(role="system", content=head.strip()), *state.messages]

    def _tool_schemas(self) -> list[dict[str, Any]]:
        specs = (self.registry.get(n) for n in sorted(self.cfg.allowed_tools))
        return [s.json_schema() for s in specs if s is not None]

    # -- 03 parse / validate / gọi tool --------------------------------------

    def _execute(self, call: ToolCall, state: LoopState, ctx: ToolContext) -> Observation:
        def blocked(status: ToolStatus, hint: str) -> Observation:
            return Observation(step=state.step, call=call, result=ToolResult(status=status, hint=hint), executed=False)

        spec = self.registry.get(call.name) if call.name in self.cfg.allowed_tools else None
        if spec is None:
            allowed = ", ".join(sorted(self.cfg.allowed_tools))
            return blocked("denied", f"Tool '{call.name}' is not in the allowlist. Allowed tools: {allowed}")
        if "identity" in call.args:
            return blocked("invalid_param", "Do not pass 'identity'; the harness attaches the caller identity.")
        args = call.args
        if spec.args_model is not None:
            try:
                # tool nhận args đã validate: có giá trị mặc định và đúng kiểu ("5" → 5)
                args = spec.args_model.model_validate(call.args).model_dump()
            except ValidationError as e:
                errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
                return blocked("invalid_param", f"Invalid arguments: {errs}")
        try:
            result = self.registry.call(call.name, args, ctx)
        except Exception as e:  # tool không được ném lỗi thô vào context
            result = ToolResult(status="error", hint=f"{type(e).__name__}: {e}")
        return Observation(step=state.step, call=call, result=result, executed=True)

    def _retry_allowed(self, call: ToolCall, state: LoopState) -> bool:
        """Gọi lại cùng (tool, args) được miễn kiểm lặp khi các lần trước liền đó đều trả
        `error` có `retryable=True`, tối đa `max_tool_retries` lần."""
        fp = fingerprint(call.name, call.args)
        retries = 0
        for o in reversed(state.observations):
            if not o.executed or fingerprint(o.call.name, o.call.args) != fp:
                continue
            if o.result.status != "error" or not o.result.retryable:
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
            spec = self.registry.get(call.name) if call.name in self.cfg.allowed_tools else None
            if spec is None:
                continue
            reason = "tool yêu cầu người duyệt" if spec.requires_approval else None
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
        identity: Any = None,
        run_id: str | None = None,
    ) -> LoopResult:
        state = LoopState(run_id=run_id or f"run_{uuid.uuid4().hex[:12]}", task=task, constraints=constraints or {})
        state.messages.append(Message(role="user", content=task))
        ctx = ToolContext(run_id=state.run_id, identity=identity)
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
                turn = self.llm.chat(self._context(state), self._tool_schemas())
                state.usage.add(turn.usage)
                span.update(turn.usage.model_dump())
                state.messages.append(Message(role="assistant", content=turn.content or "", tool_calls=turn.tool_calls))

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
                            obs = self._execute(call, state, ctx)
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
        writes = [o for o in executed if (spec := self.registry.get(o.call.name)) is not None and spec.side_effect]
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
