"""Test streaming, cancel, tool song song, transcript, sub-agent và parse response của OpenAICompatClient."""
import threading
import time
from types import SimpleNamespace as NS

from agent import Agent, AgentConfig, LLMResponse, ToolCall, ToolRegistry, Usage
from agent.llm_client import OpenAICompatClient, parse_arguments
from agent.subagent import as_tool
from agent.transcript import read_transcript


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)

    def chat(self, messages, tools):
        return self.responses.pop(0)


class FakeStreamClient(FakeClient):
    def chat_stream(self, messages, tools):
        resp = self.responses.pop(0)
        for word in resp.content.split(" "):
            yield word + " "
        yield resp


# ---- OpenAICompatClient với response giả của SDK ----

def make_client(tool_mode="native", response=None):
    client = OpenAICompatClient.__new__(OpenAICompatClient)
    client.config = AgentConfig(tool_mode=tool_mode)
    client._client = NS(chat=NS(completions=NS(create=lambda **kw: response)))
    return client


def sdk_response(content=None, tool_calls=None, usage=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls))], usage=usage)


def test_client_parses_tool_calls_and_usage():
    tc = NS(id="c1", function=NS(name="add", arguments='{"a": 1, "b": 2}'))
    usage = NS(prompt_tokens=100, completion_tokens=5, prompt_tokens_details=NS(cached_tokens=80))
    resp = make_client(response=sdk_response(None, [tc], usage)).chat([{"role": "user", "content": "x"}], [])
    assert resp.content == "" and resp.tool_calls[0].arguments == {"a": 1, "b": 2}
    assert (resp.usage.prompt_tokens, resp.usage.cached_tokens, resp.usage.estimated) == (100, 80, False)


def test_client_missing_usage_is_estimated():
    resp = make_client(response=sdk_response("hi")).chat([{"role": "user", "content": "x" * 400}], [])
    assert resp.usage.estimated and resp.usage.prompt_tokens > 0


def test_client_no_choices_raises():
    try:
        make_client(response=NS(choices=[], usage=None)).chat([], [])
    except RuntimeError as e:
        assert "choices" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_parse_arguments_edge_cases():
    assert parse_arguments(None) == {} and parse_arguments("") == {}
    assert parse_arguments("{bad") == {"_raw": "{bad"}
    assert parse_arguments("[1]") == {"_raw": "[1]"}


def test_client_stream_accumulates_tool_call_deltas():
    def chunk(content=None, tcs=None, usage=None):
        return NS(choices=[NS(delta=NS(content=content, tool_calls=tcs))] if content or tcs else [], usage=usage)

    chunks = [
        chunk("Đang "), chunk("tính"),
        chunk(tcs=[NS(index=0, id="c1", function=NS(name="add", arguments='{"a": 1,'))]),
        chunk(tcs=[NS(index=0, id=None, function=NS(name=None, arguments=' "b": 2}'))]),
        chunk(usage=NS(prompt_tokens=50, completion_tokens=3, prompt_tokens_details=None)),
    ]
    items = list(make_client(response=iter(chunks)).chat_stream([], []))
    assert items[:2] == ["Đang ", "tính"]
    final = items[-1]
    assert final.content == "Đang tính" and final.tool_calls[0].arguments == {"a": 1, "b": 2}
    assert final.usage.prompt_tokens == 50


# ---- Loop ----

def slow_registry(delay=0.3):
    reg = ToolRegistry()

    @reg.tool()
    def slow(n: int) -> int:
        """Chờ rồi trả n."""
        time.sleep(delay)
        return n

    return reg


def test_parallel_tools_keep_order_and_run_concurrently():
    calls = [ToolCall(f"c{i}", "slow", {"n": i}) for i in range(4)]
    agent = Agent(AgentConfig(), client=FakeClient([LLMResponse("", calls), LLMResponse("ok")]),
                  registry=slow_registry())
    t = time.time()
    agent.run("x")
    assert time.time() - t < 0.9  # tuần tự sẽ mất 1.2s
    assert [m["content"] for m in agent.history if m["role"] == "tool"] == ["0", "1", "2", "3"]


def test_streaming_yields_text_deltas():
    agent = Agent(AgentConfig(stream=True), client=FakeStreamClient([LLMResponse("xin chào bạn")]))
    events = list(agent.run_iter("hi"))
    assert [e.data["text"] for e in events if e.type == "text_delta"] == ["xin ", "chào ", "bạn "]
    assert events[-1].type == "final"


def test_cancel_before_tools_keeps_history_valid():
    calls = [ToolCall("c1", "slow", {"n": 1}), ToolCall("c2", "slow", {"n": 2})]
    agent = Agent(AgentConfig(), client=FakeClient([LLMResponse("", calls)]), registry=slow_registry())
    events = []
    for ev in agent.run_iter("x"):
        events.append(ev)
        if ev.type == "llm_response":
            agent.cancel()
    assert events[-1].type == "cancelled"
    tool_msgs = [m for m in agent.history if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]
    assert all(m["content"].startswith("CANCELLED") for m in tool_msgs)


def test_cancel_from_other_thread_during_long_run():
    loop_resp = LLMResponse("", [ToolCall("c", "slow", {"n": 1})])
    agent = Agent(AgentConfig(max_turns=50), client=FakeClient([loop_resp] * 50), registry=slow_registry(0.05))
    threading.Timer(0.2, agent.cancel).start()
    events = list(agent.run_iter("x"))
    assert events[-1].type == "cancelled"


def test_transcript_written(tmp_path):
    agent = Agent(AgentConfig(log_dir=str(tmp_path)), client=FakeClient([LLMResponse("ok", usage=Usage(10, 1))]))
    agent.run("hello")
    agent.end_session()
    rows = read_transcript(tmp_path / f"{agent.session_id}.jsonl")
    kinds = [r["kind"] for r in rows]
    assert kinds[0] == "session_start" and kinds[-1] == "session_end"
    assert any(r["kind"] == "message" and r["message"]["content"] == "hello" for r in rows)
    assert any(r["kind"] == "event" and r["type"] == "final" for r in rows)
    assert "api_key" not in (tmp_path / f"{agent.session_id}.jsonl").read_text(encoding="utf-8")


def test_subagent_as_tool_returns_only_final():
    def make_child():
        reg = slow_registry(0)
        child_calls = [LLMResponse("", [ToolCall("k1", "slow", {"n": 7})]), LLMResponse("Kết quả con: 7")]
        return Agent(AgentConfig(), client=FakeClient(child_calls), registry=reg)

    parent = Agent(AgentConfig(), client=FakeClient([
        LLMResponse("", [ToolCall("p1", "delegate", {"task": "tính"})]),
        LLMResponse("Cha: 7"),
    ]))
    as_tool(parent.registry, "delegate", "Giao việc cho agent con.", make_child)
    assert parent.run("x") == "Cha: 7"
    tool_msg = next(m for m in parent.history if m["role"] == "tool")
    assert tool_msg["content"].startswith("Kết quả con: 7") and "[sub-agent delegate" in tool_msg["content"]
    assert not any(m.get("tool_call_id") == "k1" for m in parent.history)  # history con không lọt sang cha


# ---- Resume từ transcript ----

def test_resume_continues_session(tmp_path):
    cfg = AgentConfig(log_dir=str(tmp_path))
    a1 = Agent(cfg, client=FakeClient([
        LLMResponse("", [ToolCall("c1", "slow", {"n": 5})], Usage(10, 1)),
        LLMResponse("Đã ghi nhớ: 5", usage=Usage(20, 2)),
    ]), registry=slow_registry(0))
    a1.run("nhớ số 5")
    path = tmp_path / f"{a1.session_id}.jsonl"

    seen = []

    class Spy(FakeClient):
        def chat(self, messages, tools):
            seen.append(messages)
            return super().chat(messages, tools)

    a2 = Agent(cfg, client=Spy([LLMResponse("Số đó là 5")]), registry=slow_registry(0))
    n = a2.resume(path)
    assert n == len(a1.history) and a2.session_id == a1.session_id
    assert a2.usage_total.prompt_tokens == 30
    assert a2.run("số nào?") == "Số đó là 5"
    assert seen[0][:len(a1.history)] == a1.history  # model thấy lại toàn bộ session cũ
    kinds = [r["kind"] for r in read_transcript(path)]
    assert "session_resume" in kinds and kinds.count("session_start") == 1


def test_resume_uses_latest_snapshot_after_history_replaced(tmp_path):
    class Compactor:
        def on_turn_end(self, agent):
            agent.history = [agent.history[0], {"role": "system", "content": "CHECKPOINT: số là 5"}]

    cfg = AgentConfig(log_dir=str(tmp_path))
    a1 = Agent(cfg, client=FakeClient([LLMResponse("ok")]), plugins=[Compactor()])
    a1.run("nhớ số 5")
    a2 = Agent(cfg, client=FakeClient([]))
    a2.resume(tmp_path / f"{a1.session_id}.jsonl")
    assert a2.history == a1.history and "CHECKPOINT" in a2.history[1]["content"]


def test_resume_repairs_dangling_tool_calls(tmp_path):
    from agent.transcript import TranscriptWriter

    w = TranscriptWriter(tmp_path, "s1")
    w.write("session_start", {"system": {"role": "system", "content": "sys"}})
    w.write("message", {"message": {"role": "user", "content": "x"}})
    w.write("message", {"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "slow", "arguments": "{}"}},
        {"id": "c2", "type": "function", "function": {"name": "slow", "arguments": "{}"}}]}})
    w.write("message", {"message": {"role": "tool", "tool_call_id": "c1", "content": "1"}})
    a = Agent(AgentConfig(), client=FakeClient([]))
    a.resume(tmp_path / "s1.jsonl")
    assert [m.get("tool_call_id") for m in a.history if m["role"] == "tool"] == ["c1", "c2"]
    assert a.history[-1]["content"].startswith("CANCELLED")


def test_build_agent_resume_by_session_id(tmp_path):
    from agent.factory import build_agent

    cfg = AgentConfig(log_dir=str(tmp_path))
    a1 = Agent(cfg, client=FakeClient([LLMResponse("ok")]))
    a1.run("hi")
    a2 = build_agent(cfg, resume=a1.session_id)
    assert a2.session_id == a1.session_id and a2.history == a1.history


def test_run_cancellable_passes_events_through():
    from agent.cli import run_cancellable

    agent = Agent(AgentConfig(), client=FakeClient([LLMResponse("ok")]))
    assert [e.type for e in run_cancellable(agent, "x")][-1] == "final"
