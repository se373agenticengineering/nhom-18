"""Test context compaction và session state (#87): checkpoint 5 mục, các tầng compaction, hội thoại dài."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import pytest

from opsagent.core.context import (
    CHECKPOINT_HEADER,
    SECTIONS,
    Checkpoint,
    CheckpointDraft,
    CompactionConfig,
    ContextCompactor,
    ToolOutputArchive,
    build_checkpoint,
    check_checkpoint,
    check_tool_pairs,
    estimate_tokens,
    is_checkpoint_message,
    llm_summarizer,
    parse_checkpoint,
    split_groups,
    summarize_tool_content,
)
from opsagent.core.llm import FakeLLMClient
from opsagent.core.loop import AgentLoop, LoopConfig
from opsagent.core.schemas import LLMResponse, Message, ToolCall, ToolResult, Usage
from opsagent.core.stop import Budget, StopReason

BIG = "x" * 4000  # một kết quả tool dài


@dataclass
class State:
    """Phần của `LoopState` mà compactor dùng."""

    task: str = "Run the month-end check"
    constraints: dict[str, Any] = field(default_factory=lambda: {"branch": "q1", "max_spend_vnd": 5_000_000})
    messages: list[Message] = field(default_factory=list)
    observations: list[Any] = field(default_factory=list)
    run_id: str = "run_t1"


class ListTracer:
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []

    def span(self, **record: Any) -> None:
        self.spans.append(record)


def result_json(tool: str, status: str = "ok", data: Any = None, hint: str | None = None) -> str:
    error = None if status == "ok" else {"code": "tool_error", "message": hint or status, "retryable": False}
    return ToolResult(tool_name=tool, status=status, data=data, hint=hint, error=error).model_dump_json(
        exclude_none=True
    )  # type: ignore[arg-type]


def group(
    i: int, tool: str = "get_rows", status: str = "ok", data: Any = None, args: dict | None = None
) -> list[Message]:
    cid = f"call_{i}"
    return [
        Message(role="assistant", content="", tool_calls=[ToolCall(id=cid, name=tool, args=args or {"i": i})]),
        Message(
            role="tool",
            tool_call_id=cid,
            name=tool,
            content=result_json(tool, status, data if data is not None else {"rows": BIG, "i": i}),
        ),
    ]


def conversation(n: int, **kw: Any) -> State:
    st = State()
    st.messages = [Message(role="user", content=st.task)]
    for i in range(1, n + 1):
        st.messages += group(i, **kw)
    return st


def compactor(tmp_path, **kw: Any) -> ContextCompactor:
    cfg = CompactionConfig(
        threshold_tokens=kw.pop("threshold_tokens", 3000),
        keep_recent_groups=kw.pop("keep", 2),
        **{k: kw.pop(k) for k in ("prune_recent_chars",) if k in kw},
    )
    return ContextCompactor(ToolOutputArchive(tmp_path / "archive"), cfg, **kw)


# ---------------------------------------------------------------------------
# Checkpoint 5 mục
# ---------------------------------------------------------------------------


def full_checkpoint() -> Checkpoint:
    return Checkpoint(
        goal="Run the month-end check",
        constraints=["branch: q1"],
        done=["get_rows({'i': 1}) -> status=ok"],
        current_state="3 of 12 steps done",
        open_items=["retry: get_rows failed"],
        next_step="Call step_4",
    )


def test_checkpoint_has_five_sections_in_order():
    text = full_checkpoint().to_markdown()
    assert text.startswith(CHECKPOINT_HEADER)
    positions = [text.index(f"### {name}") for name in SECTIONS]
    assert len(SECTIONS) == 5 and positions == sorted(positions)
    assert check_checkpoint(text) == []


def test_checkpoint_roundtrip():
    cp = full_checkpoint()
    assert parse_checkpoint(cp.to_markdown(sequence=2, reason="milestone")) == cp


def test_empty_lists_are_allowed_but_goal_state_and_next_step_are_required():
    assert check_checkpoint(Checkpoint(goal="g", current_state="s", next_step="n")) == []
    issues = check_checkpoint(Checkpoint(constraints=["a"], done=["b"], open_items=["c"]))
    assert len(issues) == 3
    assert any("Goal" in i for i in issues) and any("Current state" in i for i in issues)


@pytest.mark.parametrize("missing", SECTIONS)
def test_text_missing_any_section_is_rejected(missing):
    text = full_checkpoint().to_markdown().replace(f"### {missing}", "### Something else")
    issues = check_checkpoint(text)
    assert issues and missing in issues[0]


def test_text_with_swapped_sections_is_rejected():
    text = full_checkpoint().to_markdown()
    swapped = (
        text.replace("### Goal", "### TMP").replace("### Constraints", "### Goal").replace("### TMP", "### Constraints")
    )
    assert any("order" in i for i in check_checkpoint(swapped))


def test_plain_message_is_not_a_checkpoint():
    assert check_checkpoint("just a summary of the chat") == ["not a checkpoint"]
    assert not is_checkpoint_message(Message(role="user", content="hello"))


# ---------------------------------------------------------------------------
# Kho lưu raw output, tóm tắt, ghép cặp tool
# ---------------------------------------------------------------------------


def test_archive_roundtrip_is_idempotent(tmp_path):
    archive = ToolOutputArchive(tmp_path)
    body = result_json("get_rows", data={"rows": BIG})
    a = archive.save("run_1", "get_rows", body)
    assert archive.save("run_1", "get_rows", body).archive_id == a.archive_id
    assert archive.read("run_1", a.archive_id) == body
    assert a.summary.startswith("status=ok") and a.chars == len(body)


def test_summarize_tool_content():
    assert summarize_tool_content(result_json("t", data=[1, 2, 3])) == "status=ok; data=list[3]"
    assert "error=boom" in summarize_tool_content(result_json("t", status="error", hint="boom"))
    assert summarize_tool_content("plain text " * 50).endswith("…")


def test_split_groups_never_separates_tool_calls_from_results():
    st = conversation(4)
    head, groups = split_groups(st.messages)
    assert [m.role for m in head] == ["user"] and len(groups) == 4
    assert all(g[0].role == "assistant" and g[1].role == "tool" for g in groups)


def test_check_tool_pairs_detects_orphans():
    msgs = conversation(2).messages
    assert check_tool_pairs(msgs) == []
    assert check_tool_pairs(msgs[:-1])  # assistant cuối thiếu kết quả
    assert check_tool_pairs([msgs[0], msgs[2]])  # tool result mồ côi


# ---------------------------------------------------------------------------
# Các tầng compaction
# ---------------------------------------------------------------------------


def test_below_threshold_does_nothing(tmp_path):
    st = conversation(2)
    c = compactor(tmp_path, threshold_tokens=100_000)
    before = list(st.messages)
    assert c.maybe_compact(st) is None and st.messages == before and c.events == []


def test_prune_archives_old_outputs_keeps_recent_verbatim(tmp_path):
    st = conversation(5)
    raw_recent = [m.content for m in st.messages[-4:]]
    c = compactor(tmp_path, threshold_tokens=estimate_tokens(st.messages) - 100, keep=2)
    # ngưỡng chỉ thấp hơn một chút: prune là đủ, chưa cần checkpoint
    event = c.maybe_compact(st)
    assert event and event.archived == 3 and not event.checkpointed
    assert [m.content for m in st.messages[-4:]] == raw_recent
    old_tools = [m for m in st.messages if m.role == "tool"][:3]
    assert all(m.content.startswith("[archived a_") and BIG not in m.content for m in old_tools)
    assert event.tokens_after < event.tokens_before
    assert check_tool_pairs(st.messages) == []
    # nguyên văn vẫn lấy lại được từ file
    entry_id = re.search(r"archived (a_\w+)", old_tools[0].content).group(1)
    assert BIG in c.archive.read("run_t1", entry_id)


def test_dedupe_drops_repeated_old_results(tmp_path):
    st = State()
    st.messages = [Message(role="user", content=st.task)]
    for i in range(1, 6):  # cùng một kết quả lặp lại 5 lần
        st.messages += group(i, tool="poll", data={"status": "pending", "pad": "y" * 300}, args={"n": i})
    c = compactor(tmp_path, threshold_tokens=estimate_tokens(st.messages) - 50, keep=2)
    event = c.maybe_compact(st)
    assert event and event.deduped == 2  # 3 lượt cũ giống nhau: giữ bản mới nhất, bỏ 2 bản trước
    texts = [m.content for m in st.messages if m.role == "tool"]
    assert sum(t.startswith("[duplicate of later result") for t in texts) == 2
    assert check_tool_pairs(st.messages) == []


def test_checkpoint_replaces_old_turns_and_keeps_recent(tmp_path):
    st = conversation(8)
    recent = [m for m in st.messages[-4:]]
    c = compactor(tmp_path, threshold_tokens=800, keep=2)
    event = c.maybe_compact(st)
    assert event and event.checkpointed and event.tokens_after < event.tokens_before
    assert is_checkpoint_message(st.messages[0]) and st.messages[1:] == recent
    assert check_checkpoint(st.messages[0].content) == []
    assert check_tool_pairs(st.messages) == []
    assert not any(m.content == st.task for m in st.messages if m.role == "user")  # nhiệm vụ nằm trong Goal


def test_checkpoint_goal_constraints_and_done_come_from_code(tmp_path):
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, keep=2)
    c.maybe_compact(st)
    cp = parse_checkpoint(st.messages[0].content)
    assert cp.goal == st.task
    assert cp.constraints == ['branch: "q1"', "max_spend_vnd: 5000000"]
    assert len(cp.done) == 4 and all("get_rows" in d and "status=ok" in d for d in cp.done)
    assert "step 5" not in cp.current_state and "get_rows" in cp.current_state


def test_failed_call_stays_open_until_it_succeeds(tmp_path):
    st = State()
    st.messages = [Message(role="user", content=st.task)]
    st.messages += group(1, tool="get_po", status="error", data=None, args={"po": "PO-9"})
    st.messages += group(2, args={"i": 2})
    st.messages += group(3, args={"i": 3})
    cp = build_checkpoint("g", [], None, split_groups(st.messages)[1])
    assert len(cp.open_items) == 1 and "get_po" in cp.open_items[0] and cp.next_step.startswith("Handle the first open")
    st.messages += group(4, tool="get_po", status="ok", data={"po": "PO-9"}, args={"po": "PO-9"})
    cp = build_checkpoint("g", [], None, split_groups(st.messages)[1])
    assert cp.open_items == [] and any("get_po" in d for d in cp.done)


def test_second_compaction_carries_earlier_progress(tmp_path):
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, keep=2)
    c.maybe_compact(st)
    first = parse_checkpoint(st.messages[0].content)
    for i in range(7, 12):
        st.messages += group(i)
    event = c.maybe_compact(st)
    assert event and event.sequence == 2
    second = parse_checkpoint(st.messages[0].content)
    assert set(first.done) <= set(second.done) and len(second.done) > len(first.done)
    assert second.goal == first.goal
    assert sum(is_checkpoint_message(m) for m in st.messages) == 1  # luôn chỉ một checkpoint


def test_milestone_triggers_below_threshold(tmp_path):
    st = conversation(4)
    st.observations = [object()] * 4
    c = compactor(tmp_path, threshold_tokens=100_000, milestone=lambda s: len(s.observations) % 4 == 0)
    event = c.maybe_compact(st)
    assert event and event.reason == "milestone" and event.checkpointed
    assert c.maybe_compact(st) is None  # chưa có tool mới kể từ lần compaction trước


def test_nothing_to_compact_when_only_recent_turns(tmp_path):
    st = conversation(2)
    c = compactor(tmp_path, threshold_tokens=10, keep=2)
    assert c.maybe_compact(st) is None and len(st.messages) == 5


# ---------------------------------------------------------------------------
# Summarizer (model) luôn bị kiểm
# ---------------------------------------------------------------------------


def test_valid_summarizer_output_is_used_but_goal_and_constraints_stay(tmp_path):
    seen = {}

    def summarizer(goal, constraints, prior, transcript):
        seen.update(goal=goal, constraints=constraints, n=len(transcript))
        return CheckpointDraft(current_state="Reconciliation 3/12", open_items=["check q1 stock"], next_step="step_4")

    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, summarizer=summarizer)
    event = c.maybe_compact(st)
    cp = parse_checkpoint(st.messages[0].content)
    assert event.used_summarizer and cp.next_step == "step_4" and cp.open_items == ["check q1 stock"]
    assert cp.goal == st.task and cp.constraints and seen["goal"] == st.task
    assert all(BIG not in (m.content or "") for m in st.messages[:-4])  # model chỉ thấy bản đã prune


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda *a: None, id="returns-none"),
        pytest.param(lambda *a: (_ for _ in ()).throw(TimeoutError("llm down")), id="raises"),
    ],
)
def test_bad_summarizer_falls_back_to_code_checkpoint(tmp_path, bad):
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, summarizer=bad)
    event = c.maybe_compact(st)
    assert event.checkpointed and not event.used_summarizer and event.fallback_reason
    assert check_checkpoint(st.messages[0].content) == []


def test_empty_fields_from_summarizer_are_filled_by_code(tmp_path):
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, summarizer=lambda *a: CheckpointDraft(next_step=""))
    c.maybe_compact(st)
    cp = parse_checkpoint(st.messages[0].content)
    assert cp.next_step and cp.current_state  # lấy từ bản dựng bằng code


def test_llm_summarizer_with_structured_output(tmp_path):
    draft = {"current_state": "3/12 steps", "open_items": [], "next_step": "step_4"}
    llm = FakeLLMClient(responses=["not json", json.dumps(draft)])  # lần đầu sai, tự sửa lần hai
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, summarizer=llm_summarizer(llm))
    event = c.maybe_compact(st)
    assert event.used_summarizer and len(llm.calls) == 2
    assert parse_checkpoint(st.messages[0].content).next_step == "step_4"
    prompt = llm.calls[0]["messages"][0].content
    assert "Goal: Run the month-end check" in prompt and BIG not in prompt


def test_llm_summarizer_gives_up_after_retries_then_fallback(tmp_path):
    llm = FakeLLMClient(responses=["x", "y", "z"])
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, summarizer=llm_summarizer(llm))
    event = c.maybe_compact(st)
    assert len(llm.calls) == 3 and not event.used_summarizer and event.fallback_reason


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------


def test_compaction_writes_a_trace_span(tmp_path):
    tracer = ListTracer()
    st = conversation(6)
    c = compactor(tmp_path, threshold_tokens=800, tracer=tracer, agent="finance")
    event = c.maybe_compact(st)
    (span,) = tracer.spans
    assert span["run_id"] == "run_t1" and span["agent"] == "finance" and span["name"] == "context.compact"
    assert span["kind"] == "node" and span["output"]["tokens_before"] == event.tokens_before
    assert span["output"]["tokens_after"] == event.tokens_after < event.tokens_before
    assert span["output"]["checkpointed"] is True and span["output"]["archived"] == event.archived


# ---------------------------------------------------------------------------
# Hội thoại dài mẫu qua AgentLoop: sau compaction agent vẫn làm tiếp đúng việc
# ---------------------------------------------------------------------------

STEPS = [f"step_{n}" for n in range(1, 13)]


class ContextOnlyLLM:
    """Agent giả chỉ biết những gì nằm trong context: làm các bước theo thứ tự, bước nào đã làm (nằm trong
    checkpoint hoặc trong kết quả tool còn nguyên văn) thì bỏ qua. Mất checkpoint là nó làm lại từ step_1."""

    def __init__(self) -> None:
        self.calls: list[list[Message]] = []
        self.requested: list[str] = []

    def generate(self, messages: list[Message], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        self.calls.append(messages)
        done = {m.name for m in messages if m.role == "tool"}
        for m in messages:
            if is_checkpoint_message(m):  # chỉ tin mục Done của checkpoint, không tin chỗ khác
                done |= {
                    s for line in parse_checkpoint(m.content or "").done for s in re.findall(r"^(step_\d+)\(", line)
                }
        todo = [s for s in STEPS if s not in done]
        if not todo:
            return LLMResponse(content="All 12 steps done for branch q1.", usage=Usage(tokens_in=10))
        self.requested.append(todo[0])
        call = ToolCall(id=f"c{len(self.calls)}", name=todo[0], args={"branch": "q1"})
        return LLMResponse(tool_calls=[call], usage=Usage(tokens_in=10))


class StepRegistry:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def get(self, name: str):
        return type("T", (), {"name": name, "side_effect": False})()

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]:
        return [{"name": n} for n in allowlist]

    def execute(self, tool_name, identity, inputs=None, agent_dept=None, allowlist=None) -> ToolResult:
        self.executed.append(tool_name)
        return ToolResult(tool_name=tool_name, status="ok", data={"rows": BIG, "step": tool_name})


def run_long_session(tmp_path, compact: bool):
    llm, registry, tracer = ContextOnlyLLM(), StepRegistry(), ListTracer()
    compactor_ = compactor(tmp_path, threshold_tokens=3500, keep=2, tracer=tracer) if compact else None
    cfg = LoopConfig(
        allowed_tools=frozenset(STEPS),
        budget=Budget(max_steps=40, max_tokens=None, max_seconds=None, max_cost_usd=None),
    )
    loop = AgentLoop(llm, registry, cfg, tracer=tracer, context=compactor_)
    result = loop.run("Run the 12-step month-end check", constraints={"branch": "q1"}, run_id="run_long")
    return result, llm, registry, tracer, compactor_


def test_long_session_continues_correctly_after_compaction(tmp_path):
    result, llm, registry, tracer, comp = run_long_session(tmp_path, compact=True)
    assert result.stop_reason is StopReason.DONE and "12 steps" in (result.answer or "")
    assert registry.executed == STEPS  # đúng thứ tự, không làm lại bước nào, không bỏ bước nào
    assert comp.events and any(e.checkpointed for e in comp.events)
    assert comp.events[-1].sequence == len(comp.events) >= 2  # compaction lặp lại nhiều lần trong một phiên
    # context mỗi lần gửi cho model nhỏ hơn hẳn so với không compaction
    peak = max(estimate_tokens(m) for m in llm.calls)
    assert peak < estimate_tokens(llm.calls[-1]) * 2
    assert all(check_tool_pairs(m[1:]) == [] for m in llm.calls)  # bỏ system, mọi lần gửi đều ghép cặp đúng
    # ràng buộc yêu cầu luôn có ở đầu context và trong checkpoint
    assert all("branch" in (m[0].content or "") for m in llm.calls)
    last_cp = next(m for m in llm.calls[-1] if is_checkpoint_message(m))
    assert 'branch: "q1"' in last_cp.content
    cp = parse_checkpoint(last_cp.content)
    assert cp.open_items == [] and len(cp.done) >= 8  # tiến độ các lượt đã thu gọn vẫn còn trong mục Done
    assert [re.match(r"step_\d+", d).group() for d in cp.done] == STEPS[: len(cp.done)]
    # sự kiện compaction vào trace cùng các span của vòng lặp
    assert sum(1 for s in tracer.spans if s.get("name") == "context.compact") == len(comp.events)
    assert any(s.get("compacted") for s in tracer.spans if s.get("name") == "agent_loop.step")


def test_without_compaction_the_same_session_grows_unbounded(tmp_path):
    _, llm_plain, _, _, _ = run_long_session(tmp_path / "a", compact=False)
    _, llm_compact, _, _, _ = run_long_session(tmp_path / "b", compact=True)
    assert max(map(estimate_tokens, llm_compact.calls)) < max(map(estimate_tokens, llm_plain.calls)) / 2


def test_session_without_checkpoint_would_restart(tmp_path):
    """Đối chứng: cắt context mà không giữ checkpoint thì agent giả làm lại từ đầu, chứng tỏ test ở trên nhạy."""

    class Amnesia(ContextCompactor):
        def _rebuild(self, state, head, old, slim, recent, event):
            event.checkpointed = True
            return [Message(role="user", content="(history dropped)"), *[m for g in recent for m in g]]

    llm, registry = ContextOnlyLLM(), StepRegistry()
    cfg = LoopConfig(
        allowed_tools=frozenset(STEPS),
        budget=Budget(max_steps=40, max_tokens=None, max_seconds=None, max_cost_usd=None),
    )
    amnesia = Amnesia(ToolOutputArchive(tmp_path), CompactionConfig(threshold_tokens=3500, keep_recent_groups=2))
    AgentLoop(llm, registry, cfg, context=amnesia).run("Run the 12-step month-end check", run_id="run_x")
    assert registry.executed != STEPS and registry.executed.count("step_1") > 1


def test_compaction_failure_does_not_stop_the_loop(tmp_path):
    class Broken:
        def maybe_compact(self, state):
            raise RuntimeError("disk full")

    llm, registry, tracer = ContextOnlyLLM(), StepRegistry(), ListTracer()
    cfg = LoopConfig(
        allowed_tools=frozenset(STEPS),
        budget=Budget(max_steps=40, max_tokens=None, max_seconds=None, max_cost_usd=None),
    )
    result = AgentLoop(llm, registry, cfg, tracer=tracer, context=Broken()).run("task", run_id="run_b")
    assert result.stop_reason is StopReason.DONE and registry.executed == STEPS
    assert any("RuntimeError: disk full" in s.get("compaction_error", "") for s in tracer.spans)


# ---------------------------------------------------------------------------
# Review #129: che dữ liệu nhạy cảm, kết quả quá lớn ở lượt gần nhất, run_id hợp lệ
# ---------------------------------------------------------------------------


def test_archive_redacts_sensitive_keys_in_json(tmp_path):
    archive = ToolOutputArchive(tmp_path)
    body = result_json("get_payroll", data={"rows": [{"employee": "emp_001", "salary": 12_345_678}], "token": "abc"})
    a = archive.save("run_1", "get_payroll", body)
    saved = archive.read("run_1", a.archive_id)
    assert "12345678" not in saved and "abc" not in saved and "emp_001" in saved
    assert "12345678" not in open(a.path, encoding="utf-8").read()


@pytest.mark.parametrize("bad", ["../evil", "a/b", ""])
def test_archive_rejects_unsafe_run_id(tmp_path, bad):
    archive = ToolOutputArchive(tmp_path)
    with pytest.raises(ValueError):
        archive.save(bad, "get_rows", "x" * 10)
    with pytest.raises(ValueError):
        archive.read(bad, "a_12345678")


def test_huge_result_in_latest_turn_is_pruned_too(tmp_path):
    st = conversation(1)
    st.messages += group(2, data={"rows": "x" * 30_000})  # vượt hẳn ngưỡng 3000 token ở lượt cuối
    st.messages += group(3)
    c = compactor(tmp_path, threshold_tokens=3000, keep=2, prune_recent_chars=9000)
    event = c.maybe_compact(st)
    assert event is not None and event.archived >= 1
    assert estimate_tokens(st.messages) < 3000
    assert any("[archived " in (m.content or "") for m in st.messages if m.role == "tool")
    assert check_tool_pairs(st.messages) == []


def test_huge_result_with_only_recent_turns_still_compacts(tmp_path):
    st = State()
    st.messages = [Message(role="user", content=st.task), *group(1, data={"rows": "x" * 30_000})]
    c = compactor(tmp_path, threshold_tokens=3000, keep=2, prune_recent_chars=9000)
    assert c.maybe_compact(st) is not None
    assert estimate_tokens(st.messages) < 3000


def test_target_tokens_compacts_down_to_target_not_just_below_threshold(tmp_path):
    def build() -> State:
        msgs = [Message(role="user", content="task")]
        for i in range(30):
            cid = f"c{i}"
            msgs.append(Message(role="assistant", content="", tool_calls=[ToolCall(id=cid, name="t", args={"i": i})]))
            msgs.append(Message(role="tool", content=result_json("t", data=f"d{i}" * 100), name="t", tool_call_id=cid))
        return State(messages=msgs)

    base = CompactionConfig(threshold_tokens=1500, keep_recent_groups=8, prune_min_chars=10_000)
    plain = State(messages=build().messages)
    ContextCompactor(ToolOutputArchive(tmp_path / "a"), base).compact(plain, "threshold")
    targeted = State(messages=build().messages)
    cfg = base.model_copy(update={"target_tokens": 1000})
    event = ContextCompactor(ToolOutputArchive(tmp_path / "b"), cfg).compact(targeted, "threshold")
    assert event is not None and event.tokens_after <= 1000 < estimate_tokens(plain.messages)
    assert check_tool_pairs(targeted.messages) == []  # không tách cặp tool_call / kết quả


def test_default_compaction_config_is_unchanged_for_cs():
    cfg = CompactionConfig()
    assert (cfg.threshold_tokens, cfg.keep_recent_groups, cfg.target_tokens, cfg.chars_per_token) == (
        6000,
        2,
        None,
        3.0,
    )
    msg = [Message(role="user", content="a" * 300)]
    assert estimate_tokens(msg) == 4 + 100 and estimate_tokens(msg, chars_per_token=2) == 4 + 150
