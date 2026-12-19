"""Test agent loop harness với LLM giả — mỗi kiểu dừng một nhóm test (#86)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from opsagent.core.grounding import unsourced_claims
from opsagent.core.loop import AgentLoop, LoopConfig, LoopState
from opsagent.core.schemas import ErrorInfo, LLMResponse, Message, ToolCall, ToolResult, ToolStatus, Usage
from opsagent.core.stop import Budget, LoopDetector, StallDetector, StopReason

# ---------------------------------------------------------------------------
# Fake
# ---------------------------------------------------------------------------


class FakeLLM:
    """Trả lần lượt các lượt đã soạn; hết kịch bản thì lặp lại lượt cuối. Chữ ký như `BaseLLMClient.generate`."""

    def __init__(self, turns: list[LLMResponse | Callable[[list[Message]], LLMResponse]]):
        self.turns = turns
        self.calls: list[list[Message]] = []

    def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        self.calls.append(messages)
        turn = self.turns[min(len(self.calls) - 1, len(self.turns) - 1)]
        return turn(messages) if callable(turn) else turn


@dataclass
class FakeTool:
    """Phần của `core.tools.Tool` mà harness đọc, thêm `args_model` để fake registry validate như #17."""

    name: str
    side_effect: bool = False
    args_model: type[BaseModel] | None = None


def tool_res(status: ToolStatus, data: Any = None, hint: str | None = None, retryable: bool = False) -> ToolResult:
    """ToolResult cho fake tool; `tool_name` do FakeRegistry điền."""
    error = None if status == "ok" else ErrorInfo(code="tool_error", message=hint or status, retryable=retryable)
    return ToolResult(tool_name="?", status=status, data=data, hint=hint, error=error)


class FakeRegistry:
    """Chữ ký như `core.tools.ToolRegistry` (#17): get / get_schemas_for_agent / execute."""

    def __init__(self, tools: dict[str, tuple[FakeTool, Callable[[dict[str, Any]], ToolResult]]]):
        self.tools = tools
        self.calls: list[tuple[str, dict[str, Any], Any]] = []

    def get(self, name: str) -> FakeTool | None:
        return self.tools[name][0] if name in self.tools else None

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]:
        return [{"name": n, "description": "", "parameters": {}} for n in allowlist if n in self.tools]

    def execute(
        self,
        tool_name: str,
        identity: Any,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
    ) -> ToolResult:
        tool, fn = self.tools[tool_name]
        args = dict(inputs or {})
        if tool.args_model is not None:  # như registry #17: validate và ép kiểu trước khi chạy tool
            try:
                args = tool.args_model.model_validate(args).model_dump()
            except ValidationError as e:
                errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
                return tool_res("invalid_param", hint=f"Invalid arguments: {errs}").model_copy(
                    update={"tool_name": tool_name}
                )
        self.calls.append((tool_name, args, identity))
        return fn(args).model_copy(update={"tool_name": tool_name})


class ListTracer:
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []

    def span(self, **record: Any) -> None:
        self.spans.append(record)


class LeaveBalanceArgs(BaseModel):
    employee_id: str
    year: int


class ApproveArgs(BaseModel):
    employee_id: str
    days: int


def tool_turn(*calls: tuple[str, dict[str, Any]], tokens: int = 10, cost: float = 0.0) -> LLMResponse:
    return LLMResponse(
        tool_calls=[ToolCall(id=f"call_{i}_{name}", name=name, args=args) for i, (name, args) in enumerate(calls)],
        usage=Usage(tokens_in=tokens, tokens_out=0, cost_usd=cost),
    )


def answer(text: str) -> LLMResponse:
    return LLMResponse(content=text, usage=Usage(tokens_in=10, tokens_out=5))


def hr_registry() -> FakeRegistry:
    def balance(args: dict[str, Any]) -> ToolResult:
        if args["employee_id"] != "emp_017":
            return tool_res("no_data", hint="Không có nhân viên này; gọi search_employee để tra mã.")
        return tool_res("ok", data={"employee_id": "emp_017", "year": 2026, "remaining_days": 7})

    return FakeRegistry(
        {
            "get_leave_balance": (
                FakeTool(name="get_leave_balance", args_model=LeaveBalanceArgs),
                balance,
            ),
            "get_shift_schedule": (
                FakeTool(name="get_shift_schedule"),
                lambda a: tool_res("ok", data={"branch": a.get("branch"), "shifts": []}),
            ),
            "search_employee": (
                FakeTool(name="search_employee"),
                lambda a: tool_res("no_data", hint="Không tìm thấy; hỏi lại họ tên đầy đủ."),
            ),
            "create_leave_draft": (
                FakeTool(name="create_leave_draft", side_effect=True),
                lambda a: tool_res("ok", data={"draft_id": "LV-0042"}),
            ),
            "approve_leave": (
                FakeTool(name="approve_leave", args_model=ApproveArgs, side_effect=True),
                lambda a: tool_res("ok", data={"approved": True}),
            ),
            "boom": (FakeTool(name="boom"), lambda a: 1 / 0),
        }
    )


ALL = frozenset(
    {"get_leave_balance", "get_shift_schedule", "search_employee", "create_leave_draft", "approve_leave", "boom"}
)
APPROVE = frozenset({"approve_leave"})  # tool luôn cần người duyệt (LoopConfig.approval_tools)


def make_loop(llm: FakeLLM, registry: FakeRegistry | None = None, tracer: ListTracer | None = None, **kw: Any):
    cfg_keys = {"budget", "stall_n", "poll_tools", "max_answer_fixes", "max_tool_retries"}
    cfg = LoopConfig(
        agent="hr",
        allowed_tools=kw.pop("allowed_tools", ALL),
        approval_tools=kw.pop("approval_tools", APPROVE),
        **{k: kw.pop(k) for k in list(kw) if k in cfg_keys},
    )
    return AgentLoop(llm, registry or hr_registry(), cfg, tracer=tracer, **kw)


BALANCE = ("get_leave_balance", {"employee_id": "emp_017", "year": 2026})

# ---------------------------------------------------------------------------
# 1 · Đạt mục tiêu
# ---------------------------------------------------------------------------


def test_done_with_grounded_answer_and_tool_message_ids():
    llm = FakeLLM([tool_turn(BALANCE), answer("Nhân viên emp_017 còn 7 ngày phép năm 2026.")])
    tracer = ListTracer()
    res = make_loop(llm, tracer=tracer).run("emp_017 còn bao nhiêu ngày phép?")

    assert res.stop_reason is StopReason.DONE
    assert res.answer == "Nhân viên emp_017 còn 7 ngày phép năm 2026."
    assert res.handoff is None and res.steps == 2
    assert res.usage.tokens_in == 20 and res.usage.tokens_out == 5
    # kết quả tool vào lịch sử theo đúng tool_call_id
    second_ctx = llm.calls[1]
    assistant = next(m for m in second_ctx if m.role == "assistant")
    tool_msg = next(m for m in second_ctx if m.role == "tool")
    assert tool_msg.tool_call_id == assistant.tool_calls[0].id
    assert '"remaining_days":7' in tool_msg.content


def test_model_claiming_done_is_not_trusted_until_predicate_passes():
    """Model trả lời sớm nhưng predicate (code) chưa đạt → harness bắt làm tiếp."""
    llm = FakeLLM([answer("Xong rồi."), tool_turn(BALANCE), answer("emp_017 còn 7 ngày phép.")])

    def done(state: LoopState, ans: str) -> bool | str:
        return bool(state.results("get_leave_balance")) or "chưa đọc số dư phép"

    res = make_loop(llm, done=done).run("emp_017 còn bao nhiêu ngày phép?")
    assert res.stop_reason is StopReason.DONE
    assert res.steps == 3
    feedback = [m.content for m in llm.calls[1] if m.role == "user" and m.content.startswith("[harness]")]
    assert feedback and "chưa đọc số dư phép" in feedback[0]


# ---------------------------------------------------------------------------
# 0 · Cần người duyệt — kiểm TRƯỚC khi thực thi
# ---------------------------------------------------------------------------


def test_needs_human_before_executing_tool_marked_requires_approval():
    registry = hr_registry()
    llm = FakeLLM(
        [
            tool_turn(("create_leave_draft", {"employee_id": "emp_017", "days": 2})),
            tool_turn(("approve_leave", {"employee_id": "emp_017", "days": 2})),
        ]
    )
    res = make_loop(llm, registry).run("Duyệt 2 ngày phép cho emp_017")

    assert res.stop_reason is StopReason.NEEDS_HUMAN
    assert [c[0] for c in registry.calls] == ["create_leave_draft"]  # approve_leave không chạy
    h = res.handoff
    assert h is not None and h.pending_action is not None
    assert h.pending_action.tool == "approve_leave" and h.pending_action.args == {"employee_id": "emp_017", "days": 2}
    assert any("create_leave_draft" in s for s in h.side_effects)  # tác dụng phụ đã xảy ra
    assert h.question.endswith("?") or "?" in h.question


def test_needs_human_from_caller_guard_over_limit():
    registry = hr_registry()
    llm = FakeLLM([tool_turn(("create_leave_draft", {"employee_id": "emp_017", "days": 6}))])

    def guard(call: ToolCall, state: LoopState) -> str | None:
        if call.name == "create_leave_draft" and call.args.get("days", 0) > state.constraints["max_days"]:
            return f"vượt hạn mức {state.constraints['max_days']} ngày"
        return None

    res = make_loop(llm, registry, needs_approval=guard).run("Xin nghỉ 6 ngày", constraints={"max_days": 5})
    assert res.stop_reason is StopReason.NEEDS_HUMAN
    assert registry.calls == []
    assert "vượt hạn mức 5 ngày" in res.handoff.question
    assert res.handoff.side_effects == []


# ---------------------------------------------------------------------------
# 2 · Phát hiện lặp
# ---------------------------------------------------------------------------


def test_loop_detected_on_repeated_tool_and_args():
    bad = ("get_leave_balance", {"employee_id": "emp_999", "year": 2026})
    llm = FakeLLM([tool_turn(bad)])  # gọi mãi cùng một action
    tracer = ListTracer()
    res = make_loop(llm, tracer=tracer, budget=Budget(max_steps=10)).run("emp_999 còn bao nhiêu phép?")

    assert res.stop_reason is StopReason.LOOP
    assert res.steps == 2  # repeat_k=2: lần thứ 2 trong cửa sổ là báo động
    assert "get_leave_balance" in res.handoff.question
    assert any("no_data" in a and "search_employee" in a for a in res.handoff.attempts)


def test_args_order_does_not_hide_loop():
    det = LoopDetector(window=6, repeat_k=2)
    assert not det.check("t", {"a": 1, "b": 2})
    assert det.check("t", {"b": 2, "a": 1})


def test_loop_detector_window_and_poll_tools():
    det = LoopDetector(window=2, repeat_k=2, poll_tools=frozenset({"get_booking"}))
    assert not det.check("x", {"i": 1})
    assert not det.check("y", {})
    assert not det.check("z", {})
    assert not det.check("x", {"i": 1})  # đã trôi khỏi cửa sổ
    assert not det.check("get_booking", {"code": "4XJ2"})
    assert not det.check("get_booking", {"code": "4XJ2"})  # polling hợp lệ


def test_polling_tool_is_not_a_loop_in_harness():
    llm = FakeLLM([tool_turn(BALANCE), tool_turn(BALANCE), answer("emp_017 còn 7 ngày phép.")])
    res = make_loop(llm, poll_tools=frozenset({"get_leave_balance"})).run("emp_017 còn bao nhiêu phép?")
    assert res.stop_reason is StopReason.DONE


# ---------------------------------------------------------------------------
# 3 · Bế tắc
# ---------------------------------------------------------------------------


def test_stalled_when_progress_does_not_move():
    """Mỗi vòng đổi tool/args nên không lặp, nhưng số ràng buộc đã thoả đứng yên."""
    n = iter(range(100))
    llm = FakeLLM([lambda msgs: tool_turn(("search_employee", {"name": f"Lan {next(n)}"}))])
    res = make_loop(llm, progress=lambda s: 1, stall_n=3, budget=Budget(max_steps=20)).run("Tìm nhân viên Lan")

    assert res.stop_reason is StopReason.STALLED
    assert res.steps == 4  # vòng 1 ghi mốc, đứng yên 3 vòng sau
    assert "search_employee" in res.handoff.question
    assert len(res.handoff.attempts) == 4


def test_stall_detector_resets_on_progress():
    det = StallDetector(stall_n=2)
    assert [det.check(p) for p in [0, 0, 1, 1, 1]] == [False, False, False, False, True]


# ---------------------------------------------------------------------------
# 4 · Hết ngân sách (kiểm cuối cùng)
# ---------------------------------------------------------------------------


def _distinct_calls() -> Callable[[list[Message]], LLMResponse]:
    n = iter(range(1000))
    return lambda msgs: tool_turn(("get_shift_schedule", {"branch": f"b{next(n)}"}), tokens=100, cost=0.01)


@pytest.mark.parametrize(
    ("budget", "steps", "needle"),
    [
        (Budget(max_steps=3, max_tokens=None, max_seconds=None, max_cost_usd=None), 3, "vòng 3/3"),
        (Budget(max_steps=50, max_tokens=250, max_seconds=None, max_cost_usd=None), 3, "token 300/250"),
        (Budget(max_steps=50, max_tokens=None, max_seconds=None, max_cost_usd=0.04), 4, "chi phí"),
        (Budget(max_steps=50, max_tokens=None, max_seconds=5, max_cost_usd=None), 2, "thời gian 5.0s/5s"),
    ],
)
def test_budget_exhausted(budget: Budget, steps: int, needle: str):
    ticks = iter(range(0, 10_000))  # mỗi lần đọc đồng hồ +1 giây
    res = make_loop(FakeLLM([_distinct_calls()]), budget=budget, clock=lambda: float(next(ticks))).run("Xem lịch ca")
    assert res.stop_reason is StopReason.BUDGET_EXHAUSTED
    assert res.steps == steps
    assert needle in res.handoff.question
    assert "Đã chạy" in res.handoff.progress


def test_budget_is_checked_last_so_loop_keeps_its_diagnosis():
    """Vòng 2 vừa lặp vừa chạm trần vòng: phải báo `loop`, không phải `budget_exhausted`."""
    llm = FakeLLM([tool_turn(("search_employee", {"name": "Lan"}))])
    res = make_loop(llm, budget=Budget(max_steps=2)).run("Tìm Lan")
    assert res.stop_reason is StopReason.LOOP


# ---------------------------------------------------------------------------
# Chống lỗi theo bảng failure mode
# ---------------------------------------------------------------------------


def test_tool_outside_allowlist_is_blocked():
    registry = hr_registry()
    llm = FakeLLM([tool_turn(("get_payroll", {"month": "2026-10"})), answer("Không xem được bảng lương.")])
    res = make_loop(llm, registry, allowed_tools=frozenset({"get_leave_balance"})).run("Lương tháng 10?")

    assert res.stop_reason is StopReason.DONE
    assert registry.calls == []
    tool_msg = next(m for m in llm.calls[1] if m.role == "tool")
    assert '"status":"denied"' in tool_msg.content and "get_leave_balance" in tool_msg.content


def test_registered_tool_not_in_allowlist_is_blocked():
    registry = hr_registry()
    llm = FakeLLM([tool_turn(("approve_leave", {"employee_id": "emp_017", "days": 1})), answer("Không được phép.")])
    res = make_loop(llm, registry, allowed_tools=frozenset({"get_leave_balance"})).run("Duyệt phép")
    assert res.stop_reason is StopReason.DONE and registry.calls == []


def test_invalid_args_are_rejected_before_call():
    registry = hr_registry()
    llm = FakeLLM(
        [
            tool_turn(("get_leave_balance", {"employee_id": "emp_017", "year": "năm nay"})),
            tool_turn(BALANCE),
            answer("Còn 7 ngày."),
        ]
    )
    res = make_loop(llm, registry).run("emp_017 còn bao nhiêu phép?")
    assert res.stop_reason is StopReason.DONE
    assert len(registry.calls) == 1  # chỉ lần gọi đúng schema
    first_tool_msg = next(m for m in llm.calls[1] if m.role == "tool")
    assert '"status":"invalid_param"' in first_tool_msg.content and "year" in first_tool_msg.content


def test_model_cannot_pass_identity_and_harness_attaches_it():
    registry = hr_registry()
    llm = FakeLLM(
        [
            tool_turn(("get_shift_schedule", {"branch": "q1", "identity": {"role": "director"}})),
            tool_turn(("get_shift_schedule", {"branch": "q1"})),
            answer("Chưa có ca nào ở q1."),
        ]
    )
    who = {"user_id": "emp_017", "role": "staff"}
    res = make_loop(llm, registry).run("Lịch ca q1", identity=who)
    assert res.stop_reason is StopReason.DONE
    assert len(registry.calls) == 1 and registry.calls[0][2] == who


def test_tool_exception_becomes_error_status():
    llm = FakeLLM([tool_turn(("boom", {})), answer("Hệ thống lỗi, chưa có dữ liệu.")])
    res = make_loop(llm).run("Thử")
    assert res.stop_reason is StopReason.DONE
    tool_msg = next(m for m in llm.calls[1] if m.role == "tool")
    assert '"status":"error"' in tool_msg.content and "ZeroDivisionError" in tool_msg.content


def test_fabricated_number_is_blocked_then_fixed():
    """Slide trang 57: tool không trả giá nhưng model vẫn nói số tiền."""
    llm = FakeLLM(
        [
            tool_turn(BALANCE),
            answer("emp_017 còn 7 ngày phép, được trả 1.250.000đ phụ cấp."),
            answer("emp_017 còn 7 ngày phép; dữ liệu phụ cấp chưa có."),
        ]
    )
    res = make_loop(llm).run("emp_017 còn bao nhiêu phép?")
    assert res.stop_reason is StopReason.DONE
    assert "1.250.000" not in res.answer
    feedback = next(m.content for m in llm.calls[2] if m.role == "user" and m.content.startswith("[harness]"))
    assert "'1.250.000'" in feedback


def test_fabricated_number_persisting_hands_off_to_human():
    llm = FakeLLM([tool_turn(BALANCE), answer("emp_017 còn 9 ngày phép.")])
    res = make_loop(llm, max_answer_fixes=2).run("emp_017 còn bao nhiêu phép?")
    assert res.stop_reason is StopReason.STALLED  # sửa mãi không qua là bế tắc, dừng bất thường
    assert res.answer is None
    assert res.steps == 4  # 1 vòng tool + 3 câu trả lời bị chặn
    assert sum("câu trả lời bị chặn" in a for a in res.handoff.attempts) == 3
    assert "'9'" in res.handoff.question


def test_constraints_are_kept_in_context_and_checked_before_answer():
    llm = FakeLLM(
        [
            tool_turn(BALANCE),
            answer("Đề xuất cho emp_017 nghỉ 7 ngày."),
            answer("Đề xuất cho emp_017 nghỉ 2 ngày, còn 7 ngày phép."),
        ]
    )

    def check(ans: str, state: LoopState) -> list[str]:
        return (
            [] if f"nghỉ {state.constraints['days']} ngày" in ans else [f"phải đúng {state.constraints['days']} ngày"]
        )

    res = make_loop(llm, check_constraints=check).run("emp_017 xin nghỉ 2 ngày", constraints={"days": 2})
    assert res.stop_reason is StopReason.DONE
    # ràng buộc nằm cố định ở system message của mọi vòng
    assert all("'days': 2" in call[0].content for call in llm.calls)


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("turns", "expected"),
    [
        ([tool_turn(BALANCE), answer("Còn 7 ngày.")], StopReason.DONE),
        ([tool_turn(("search_employee", {"name": "x"}))], StopReason.LOOP),
        ([tool_turn(("approve_leave", {"employee_id": "emp_017", "days": 1}))], StopReason.NEEDS_HUMAN),
    ],
)
def test_trace_has_one_span_per_step_and_stop_reason(turns, expected):
    tracer = ListTracer()
    res = make_loop(FakeLLM(turns), tracer=tracer).run("x", run_id="run_test")
    steps = [s for s in tracer.spans if s["name"] == "agent_loop.step"]
    end = [s for s in tracer.spans if s["name"] == "agent_loop.end"]
    assert len(steps) == res.steps and len(end) == 1
    assert steps[-1]["stop_reason"] == end[0]["stop_reason"] == expected.value
    assert all(s["run_id"] == "run_test" and s["agent"] == "hr" and "duration_ms" in s for s in steps)
    assert all("stop_reason" not in s for s in steps[:-1])


@pytest.mark.parametrize("reason", [StopReason.LOOP, StopReason.STALLED, StopReason.BUDGET_EXHAUSTED, StopReason.ERROR])
def test_abnormal_stops_are_never_silent(reason):
    assert not reason.is_normal


# ---------------------------------------------------------------------------
# Validator đối chiếu
# ---------------------------------------------------------------------------


def test_grounding_matches_slide_example():
    sources = [
        "Đơn ORD-88123 giao tới đâu rồi, và tổng tiền bao nhiêu?",
        {"status": "in_transit", "carrier": "GHN", "customer_id": "CUS-4471"},
        {"last_scan": "Kho trung chuyển Bình Dương", "scanned_at": "06/09 18:40"},
    ]
    ans = (
        "Đơn ORD-88123 đang giao, quét gần nhất lúc 18:40 06/09. "
        "Tổng tiền 1.250.000đ, đã gồm 30.000đ phí vận chuyển, thẻ VISA đuôi 4412."
    )
    assert [c.text for c in unsourced_claims(ans, sources)] == ["1.250.000", "30.000", "4412"]


def test_grounding_normalises_formats():
    sources = [{"price": 1850000, "depart": "2026-10-07", "rating": 4.2, "id": "VN122"}]
    ans = "Chuyến VN122 ngày 07/10/2026, giá 1.850.000đ, đánh giá 4,2, năm 2026."
    assert unsourced_claims(ans, sources) == []
    assert [c.text for c in unsourced_claims("Chuyến VN134 ngày 08/10", sources)] == ["08/10", "VN134"]


# ---------------------------------------------------------------------------
# Sửa sau review
# ---------------------------------------------------------------------------


def test_llm_error_ends_run_with_handoff_and_trace():
    class BrokenLLM:
        def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
            raise TimeoutError("read timeout")

    tracer = ListTracer()
    res = AgentLoop(
        BrokenLLM(), hr_registry(), LoopConfig(allowed_tools=ALL, approval_tools=APPROVE), tracer=tracer
    ).run("Còn mấy ngày phép?")
    assert res.stop_reason is StopReason.ERROR
    assert res.handoff is not None and "TimeoutError" in res.handoff.question
    assert tracer.spans[0]["error"] == "TimeoutError: read timeout"
    assert tracer.spans[-1]["name"] == "agent_loop.end"


def test_tool_receives_validated_and_coerced_args():
    reg = hr_registry()
    llm = FakeLLM([tool_turn(("get_leave_balance", {"employee_id": "emp_017", "year": "2026"})), answer("Còn 7 ngày.")])
    AgentLoop(llm, reg, LoopConfig(allowed_tools=ALL, approval_tools=APPROVE)).run(
        "emp_017 còn mấy ngày phép năm 2026?"
    )
    assert reg.calls[0][1] == {"employee_id": "emp_017", "year": 2026}


def test_approval_is_checked_for_whole_turn_before_any_tool_runs():
    reg = hr_registry()
    llm = FakeLLM(
        [
            tool_turn(
                ("create_leave_draft", {"employee_id": "emp_017"}),
                ("approve_leave", {"employee_id": "emp_017", "days": 2}),
            )
        ]
    )
    res = AgentLoop(llm, reg, LoopConfig(allowed_tools=ALL, approval_tools=APPROVE)).run(
        "Tạo và duyệt đơn nghỉ 2 ngày cho emp_017"
    )
    assert res.stop_reason is StopReason.NEEDS_HUMAN
    assert res.handoff is not None and res.handoff.pending_action is not None
    assert res.handoff.pending_action.tool == "approve_leave"
    assert reg.calls == []
    assert res.handoff.side_effects == []


def test_rejected_answer_hint_is_readable():
    llm = FakeLLM([answer("Còn 9 ngày."), answer("Không có dữ liệu.")])
    AgentLoop(llm, hr_registry(), LoopConfig(allowed_tools=ALL, approval_tools=APPROVE)).run("Còn mấy ngày phép?")
    assert "Answer rejected: not found" in llm.calls[1][-1].content


# ---------------------------------------------------------------------------
# Self-review đợt 1
# ---------------------------------------------------------------------------


def test_repeated_write_is_stopped_before_it_runs_again():
    reg = hr_registry()
    draft = ("create_leave_draft", {"employee_id": "emp_017", "days": 2})
    res = make_loop(FakeLLM([tool_turn(draft)]), reg).run("Tạo đơn nghỉ 2 ngày cho emp_017")
    assert res.stop_reason is StopReason.LOOP
    assert [c[0] for c in reg.calls] == ["create_leave_draft"]  # lần trùng thứ 2 không chạy


def test_caller_callback_error_ends_run_with_error_handoff():
    def progress(state: LoopState) -> int:
        raise KeyError("missing_field")

    tracer = ListTracer()
    res = make_loop(FakeLLM([tool_turn(BALANCE)]), tracer=tracer, progress=progress).run("x")
    assert res.stop_reason is StopReason.ERROR and not res.stop_reason.is_normal
    assert res.handoff is not None and "KeyError" in res.handoff.question
    assert "KeyError" in tracer.spans[0]["error"] and tracer.spans[-1]["name"] == "agent_loop.end"


def test_failed_write_is_listed_as_uncertain_side_effect():
    reg = hr_registry()
    reg.tools["create_leave_draft"] = (
        FakeTool(name="create_leave_draft", side_effect=True),
        lambda a: tool_res("error", hint="tool_timeout"),
    )
    llm = FakeLLM([tool_turn(("create_leave_draft", {"employee_id": "emp_017"})), answer("Đã tạo LV-9999.")])
    res = make_loop(llm, reg, max_answer_fixes=0).run("Tạo đơn nghỉ cho emp_017")
    assert res.handoff is not None
    assert res.handoff.side_effects == []
    assert len(res.handoff.uncertain_side_effects) == 1
    assert "create_leave_draft" in res.handoff.uncertain_side_effects[0]
    assert "tool_timeout" in res.handoff.uncertain_side_effects[0]


def test_grounding_allows_counts_and_totals_from_tool_results():
    stock = {
        "short_items": [
            {"branch": "Bình Thạnh", "item": "sữa tươi", "missing": 16},
            {"branch": "Quận 1", "item": "sữa tươi", "missing": 4},
            {"branch": "Thủ Đức", "item": "đá viên", "missing": 10},
        ]
    }
    ans = "Có 3 chi nhánh thiếu hàng, tổng cộng thiếu 30 đơn vị."
    assert unsourced_claims(ans, [stock]) == []
    assert [c.text for c in unsourced_claims("Có 4 chi nhánh thiếu, tổng 31 đơn vị.", [stock])] == ["31"]


def test_grounding_ignores_list_ordinals_and_letter_digit_codes():
    sources = [{"employee_id": "emp_017", "remaining_days": 7}]
    ans = "1. emp_017 còn 7 ngày phép.\n2) Áp dụng cho Q3, kênh B2B, theo UC01."
    assert unsourced_claims(ans, sources) == []
    # số tiền dính đơn vị vẫn bị bắt
    assert [c.text for c in unsourced_claims("Phụ cấp 500.000đ.", sources)] == ["500.000"]


# ---------------------------------------------------------------------------
# Review PR #100: thử lại sau lỗi retryable, grounding chỉ đếm danh sách cấp gốc, giữ traceback
# ---------------------------------------------------------------------------


def flaky_registry(fail_times: int, retryable: bool = True) -> FakeRegistry:
    """get_leave_balance trả `error` `fail_times` lần đầu, sau đó trả dữ liệu thật."""
    reg = hr_registry()
    spec, ok = reg.tools["get_leave_balance"]
    state = {"n": 0}

    def call(args: dict[str, Any]) -> ToolResult:
        state["n"] += 1
        if state["n"] <= fail_times:
            return tool_res("error", hint="HR timeout", retryable=retryable)
        return ok(args)

    reg.tools["get_leave_balance"] = (spec, call)
    return reg


def test_retry_after_retryable_error_is_not_a_loop():
    reg = flaky_registry(fail_times=1)
    llm = FakeLLM([tool_turn(BALANCE), tool_turn(BALANCE), answer("emp_017 còn 7 ngày phép.")])
    res = make_loop(llm, reg).run("emp_017 còn mấy ngày phép năm 2026?")
    assert res.stop_reason is StopReason.DONE
    assert len(reg.calls) == 2


def test_retry_after_non_retryable_error_is_still_a_loop():
    reg = flaky_registry(fail_times=5, retryable=False)
    res = make_loop(FakeLLM([tool_turn(BALANCE)]), reg, budget=Budget(max_steps=10)).run("Còn mấy ngày phép?")
    assert res.stop_reason is StopReason.LOOP
    assert len(reg.calls) == 1


def test_retryable_error_retries_are_capped():
    reg = flaky_registry(fail_times=10)
    res = make_loop(FakeLLM([tool_turn(BALANCE)]), reg, budget=Budget(max_steps=10)).run("Còn mấy ngày phép?")
    assert res.stop_reason is StopReason.LOOP
    assert len(reg.calls) == 3  # 1 lần đầu + max_tool_retries=2 lần thử lại


def test_grounding_does_not_count_nested_list_lengths():
    sources = [{"branches": [{"name": "Q1", "shifts": [{"id": "s1"}, {"id": "s2"}]}]}]
    assert unsourced_claims("Có 1 chi nhánh.", sources) == []
    assert [c.text for c in unsourced_claims("Có 2 ca làm.", sources)] == ["2"]


def test_unexpected_error_keeps_traceback_in_trace():
    class BrokenLLM:
        def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
            raise KeyError("bug")

    tracer = ListTracer()
    res = AgentLoop(
        BrokenLLM(), hr_registry(), LoopConfig(allowed_tools=ALL, approval_tools=APPROVE), tracer=tracer
    ).run("x")
    assert res.stop_reason is StopReason.ERROR
    assert "KeyError" in tracer.spans[0]["traceback"]


def test_raise_errors_reraises_unexpected_error():
    class BrokenLLM:
        def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
            raise KeyError("bug")

    with pytest.raises(KeyError):
        AgentLoop(
            BrokenLLM(), hr_registry(), LoopConfig(allowed_tools=ALL, approval_tools=APPROVE, raise_errors=True)
        ).run("x")


# ---------------------------------------------------------------------------
# Mở rộng cho orchestrator agent (#238 E1b): effort, tin đầu vào, nguồn đối chiếu bổ sung, câu bị chặn
# ---------------------------------------------------------------------------


class EffortLLM(FakeLLM):
    def generate(self, messages, tools=None, effort="low"):  # noqa: ANN001
        self.efforts = [*getattr(self, "efforts", []), effort]
        return super().generate(messages, tools)


class KwargsLLM(FakeLLM):
    """Giống wrapper đo token: nhận **kwargs nhưng LLM bên trong không có `effort`."""

    def generate(self, *args, **kwargs):  # noqa: ANN002, ANN003
        if "effort" in kwargs:
            raise TypeError("generate() got an unexpected keyword argument 'effort'")
        return super().generate(*args, **kwargs)


def effort_loop(llm, **cfg):
    return AgentLoop(llm, hr_registry(), LoopConfig(agent="hr", allowed_tools=ALL, **cfg))


def test_effort_is_passed_only_when_configured_and_accepted():
    llm = EffortLLM([answer("Xong.")])
    effort_loop(llm, effort="low").run("hi")
    assert llm.efforts == ["low"]
    plain = FakeLLM([answer("Xong.")])
    assert effort_loop(plain, effort="low").run("hi").stop_reason is StopReason.DONE  # LLM không có tham số: bỏ qua
    kw = KwargsLLM([answer("Xong."), answer("Xong.")])
    loop = effort_loop(kw, effort="low")
    assert loop.run("hi").stop_reason is StopReason.DONE and loop.run("hi").stop_reason is StopReason.DONE
    assert loop._effort_ok is False  # lần sau không thử lại
    unset = EffortLLM([answer("Xong.")])
    effort_loop(unset).run("hi")
    assert unset.efforts == ["low"]  # mặc định của chữ ký, loop không truyền gì


def test_initial_messages_and_extra_grounding_sources_and_rejected_answers():
    pre = [Message(role="user", content="<session_context>x</session_context>"), Message(role="user", content="3500")]
    llm = FakeLLM([answer("Có 9999 cái."), answer("Vẫn 9999 cái.")])
    cfg = LoopConfig(agent="hr", allowed_tools=ALL, system_prompt="SYS", max_answer_fixes=1)
    loop = AgentLoop(llm, hr_registry(), cfg, grounding_sources=lambda state: ["tổng 3500"])
    res = loop.run("3500", messages=pre)
    assert [m.role for m in llm.calls[0]] == ["system", "user", "user"] and llm.calls[0][0].content == "SYS"
    assert res.stop_reason is StopReason.STALLED and res.answer is None
    assert [a for a, _ in res.rejected_answers] == ["Có 9999 cái.", "Vẫn 9999 cái."]
    assert "9999" in res.rejected_answers[-1][1][0]
    ok = AgentLoop(FakeLLM([answer("Có 3500.")]), hr_registry(), cfg, grounding_sources=lambda s: ["tổng 3500"])
    assert ok.run("hi", messages=pre).answer == "Có 3500."
