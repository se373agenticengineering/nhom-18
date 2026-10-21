"""Test core loop bằng FakeClient (không gọi API thật)."""
from agent import Agent, AgentConfig, LLMResponse, ToolCall, ToolRegistry, Usage
from agent.llm_client import parse_prompt_tool_calls


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.seen = []

    def chat(self, messages, tools):
        self.seen.append((list(messages), tools))
        return self.responses.pop(0)


def make_registry():
    reg = ToolRegistry()

    @reg.tool()
    def add(a: int, b: int) -> int:
        """Cộng hai số."""
        return a + b

    return reg


def test_schema_inferred():
    fn = make_registry().schemas()[0]["function"]
    assert fn["name"] == "add" and fn["parameters"]["required"] == ["a", "b"]
    assert fn["parameters"]["properties"]["a"]["type"] == "integer"


def test_tool_loop_native():
    client = FakeClient([
        LLMResponse("", [ToolCall("c1", "add", {"a": 2, "b": 3})], Usage(10, 2)),
        LLMResponse("Kết quả là 5", [], Usage(15, 3)),
    ])
    agent = Agent(AgentConfig(), client=client, registry=make_registry())
    assert agent.run("2+3?") == "Kết quả là 5"
    roles = [m["role"] for m in agent.history]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert agent.history[3]["content"] == "5"
    assert agent.usage_total.prompt_tokens == 25


def test_unknown_tool_and_error_returned_as_text():
    client = FakeClient([
        LLMResponse("", [ToolCall("c1", "nope", {}), ToolCall("c2", "add", {"a": 1})]),
        LLMResponse("xong"),
    ])
    agent = Agent(AgentConfig(), client=client, registry=make_registry())
    agent.run("x")
    assert "không tồn tại" in agent.history[3]["content"]
    assert agent.history[4]["content"].startswith("ERROR: TypeError")


def test_max_turns_stops():
    loop_resp = LLMResponse("", [ToolCall("c", "add", {"a": 1, "b": 1})])
    agent = Agent(AgentConfig(max_turns=3), client=FakeClient([loop_resp] * 3), registry=make_registry())
    events = list(agent.run_iter("x"))
    assert events[-1].type == "error" and "max_turns" in events[-1].data["message"]


def test_hooks_inject_and_rewrite():
    class Plugin:
        def on_session_start(self, agent):
            agent.state["started"] = True

        def before_llm_call(self, agent, messages):
            return messages + [{"role": "system", "content": "MEMORY: dùng PostgreSQL"}]

        def after_tool_call(self, agent, call, result):
            return f"[pruned] {result}"

    client = FakeClient([LLMResponse("", [ToolCall("c1", "add", {"a": 1, "b": 1})]), LLMResponse("ok")])
    agent = Agent(AgentConfig(), client=client, registry=make_registry(), plugins=[Plugin()])
    agent.run("x")
    assert agent.state["started"]
    assert client.seen[0][0][-1]["content"] == "MEMORY: dùng PostgreSQL"
    assert len(agent.history) == 5  # inject không làm bẩn history gốc
    assert agent.history[3]["content"] == "[pruned] 2"


def test_prompt_mode_parsing_and_messages():
    text = 'Gọi tool:\n```tool\n{"name": "add", "arguments": {"a": 4, "b": 5}}\n```'
    calls = parse_prompt_tool_calls(text)
    assert calls[0].name == "add" and calls[0].arguments == {"a": 4, "b": 5}

    client = FakeClient([LLMResponse(text, calls), LLMResponse("9")])
    agent = Agent(AgentConfig(tool_mode="prompt"), client=client, registry=make_registry())
    assert agent.run("4+5") == "9"
    assert agent.history[3]["role"] == "user" and "9" in agent.history[3]["content"]


def test_plugin_emit_is_yielded():
    class P:
        def on_session_start(self, agent):
            agent.emit("memory_injected", {"text": "abc"})

    agent = Agent(AgentConfig(), client=FakeClient([LLMResponse("ok")]), plugins=[P()])
    types = [e.type for e in agent.run_iter("x")]
    assert types[0] == "memory_injected" and types[-1] == "final"


def test_unknown_arguments_dropped():
    reg = make_registry()
    assert reg.execute("add", {"a": 1, "b": 2, "reason": "vì sao"}) == "3"
