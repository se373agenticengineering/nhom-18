"""Test client Claude gốc (core/llm_anthropic.py) bằng SDK giả, và phần Qwen/cost/timeout của core/llm.py.

Không gọi API thật: mọi lượt gọi đi qua `StubSDK` ghi lại tham số và trả phản hồi dựng sẵn.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from opsagent.core.llm import (
    FakeLLMClient,
    LLMRefusalError,
    LLMTruncatedError,
    OpenAILLMClient,
    calculate_cost,
    get_llm,
    is_dashscope,
)
from opsagent.core.llm_anthropic import AnthropicLLMClient
from opsagent.core.loop import AgentLoop, LoopConfig
from opsagent.core.schemas import AssistantTurn, LLMResponse, Message, ToolCall, ToolResult, Usage


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in (
        "LLM_PRICE_IN",
        "LLM_PRICE_OUT",
        "LLM_PRICE_CACHED",
        "LLM_PRICE_CACHE_WRITE",
        "LLM_REASONING_EFFORT",
        "LLM_MODEL",
        "LLM_API_KEY",
        "ANTHROPIC_API_KEY",
        "LLM_BASE_URL",
    ):
        monkeypatch.delenv(k, raising=False)


# -- SDK giả -------------------------------------------------------------------


class Block(SimpleNamespace):
    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        return {k: v for k, v in vars(self).items() if not (exclude_none and v is None)}


def text(t: str) -> Block:
    return Block(type="text", text=t)


def thinking(sig: str = "sig-1", body: str = "") -> Block:
    return Block(type="thinking", thinking=body, signature=sig)


def tool_use(id_: str, name: str, **inp: Any) -> Block:
    return Block(type="tool_use", id=id_, name=name, input=inp)


def reply(blocks, stop="end_turn", inp=10, out=5, read=0, write=0) -> SimpleNamespace:
    usage = SimpleNamespace(
        input_tokens=inp, output_tokens=out, cache_read_input_tokens=read, cache_creation_input_tokens=write
    )
    return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage)


class StubSDK:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self.replies.pop(0)


def make(*replies, **kw) -> tuple[AnthropicLLMClient, StubSDK]:
    sdk = StubSDK(*replies)
    return AnthropicLLMClient(client=sdk, **kw), sdk


# -- chuyển đổi tin nhắn -------------------------------------------------------


def test_default_model_and_key_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k-test")
    with patch("anthropic.Anthropic") as ctor:
        c = AnthropicLLMClient()
    assert c.model == "claude-haiku-5-5" and c.provider == "anthropic"
    kwargs = ctor.call_args.kwargs
    assert kwargs["api_key"] == "k-test" and kwargs["timeout"] == 60.0 and kwargs["max_retries"] == 2


def test_missing_key_raises():
    with pytest.raises(ValueError, match="API key"):
        AnthropicLLMClient()


def test_get_llm_anthropic(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "k")
    with patch("anthropic.Anthropic"):
        c = get_llm()
    assert isinstance(c, AnthropicLLMClient) and c.model == "claude-haiku-5-5"


def test_system_tools_and_no_sampling_params():
    c, sdk = make(reply([text("xin chào")]))
    tools = [
        {
            "type": "function",
            "function": {"name": "hr_mcp.get_leave_balance", "description": "d", "parameters": {"type": "object"}},
        }
    ]
    res = c.generate(
        [Message(role="system", content="SYS"), Message(role="user", content="hi")],
        tools=tools,
        temperature=0.7,
        response_format={"type": "json_object"},
    )
    assert res.content == "xin chào" and res.provider == "anthropic" and res.model == "claude-haiku-5-5"
    call = sdk.calls[0]
    for banned in ("temperature", "top_p", "top_k", "response_format", "fallbacks", "thinking"):
        assert banned not in call
    assert call["model"] == "claude-haiku-5-5"
    assert call["system"] == [{"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral"}}]
    assert call["cache_control"] == {"type": "ephemeral"}
    assert call["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    assert call["tools"][0]["name"] == "hr_mcp__get_leave_balance"
    assert call["tools"][0]["input_schema"] == {"type": "object"}


def test_tool_name_roundtrip_and_tool_use_parsing():
    c, _ = make(reply([text("để tôi tra"), tool_use("tu_1", "hr_mcp__get_leave_balance", employee_id="e1")]))
    tools = [{"name": "hr_mcp.get_leave_balance", "description": "", "parameters": {"type": "object"}}]
    res = c.generate([Message(role="user", content="phép còn bao nhiêu")], tools=tools)
    assert res.tool_calls == [ToolCall(id="tu_1", name="hr_mcp.get_leave_balance", args={"employee_id": "e1"})]
    assert res.content == "để tôi tra"


def test_parallel_tool_results_merged_into_one_user_message():
    c, sdk = make(reply([text("xong")]))
    ok = ToolResult(tool_name="a", status="ok", data=1).model_dump_json()
    bad = ToolResult(tool_name="b", status="error", data=None).model_dump_json()
    msgs = [
        Message(role="user", content="làm hai việc"),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="t1", name="a.x", args={"p": 1}), ToolCall(id="t2", name="b.y", args={})],
        ),
        Message(role="tool", content=ok, tool_call_id="t1", name="a.x"),
        Message(role="tool", content=bad, tool_call_id="t2", name="b.y"),
    ]
    c.generate(msgs)
    sent = sdk.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert [b["name"] for b in sent[1]["content"]] == ["a__x", "b__y"]
    results = sent[2]["content"]
    assert [b["type"] for b in results] == ["tool_result", "tool_result"]
    assert results[0]["tool_use_id"] == "t1" and "is_error" not in results[0]
    assert results[1]["tool_use_id"] == "t2" and results[1]["is_error"] is True


def test_dict_messages_openai_style_are_converted():
    c, sdk = make(reply([text("ok")]))
    c.generate(
        [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "q"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t.x", "arguments": '{"a": 1}'}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "kq"},
        ]
    )
    sent = sdk.calls[0]["messages"]
    assert sent[1]["content"] == [{"type": "tool_use", "id": "c1", "name": "t__x", "input": {"a": 1}}]
    assert sent[2]["content"] == [{"type": "tool_result", "tool_use_id": "c1", "content": "kq"}]


def test_reads_content_by_type_when_first_block_is_thinking():
    c, _ = make(reply([thinking(), text("đáp án")]))
    res = c.generate([Message(role="user", content="q")])
    assert res.content == "đáp án"
    assert res.provider_blocks == [
        {"type": "thinking", "thinking": "", "signature": "sig-1"},
        {"type": "text", "text": "đáp án"},
    ]


def test_provider_blocks_not_dumped_and_none_without_thinking():
    c, _ = make(reply([text("a")]))
    assert c.generate([Message(role="user", content="q")]).provider_blocks is None
    m = Message(role="assistant", content="x", provider_blocks=[{"type": "thinking", "thinking": "", "signature": "s"}])
    assert "provider_blocks" not in m.model_dump()
    assert "provider_blocks" not in m.model_dump_json()
    assert "provider_blocks" not in LLMResponse(provider_blocks=[{"a": 1}]).model_dump()
    assert "provider_blocks" not in AssistantTurn(provider_blocks=[{"a": 1}]).model_dump()


# -- giữ khối thinking qua 2 vòng tool -------------------------------------------


class _Tool:
    name = "get_x"
    side_effect = False
    args_model = None


class _Registry:
    """Registry tối thiểu cho AgentLoop (cùng chữ ký ToolRegistry): một tool đọc `get_x`."""

    def get(self, name):
        return _Tool() if name == "get_x" else None

    def get_schemas_for_agent(self, allowlist):
        return [{"name": "get_x", "description": "", "parameters": {"type": "object"}}]

    def execute(self, tool_name, identity, inputs=None, agent_dept=None, allowlist=None):
        return ToolResult(tool_name=tool_name, status="ok", data={"v": 1})


def test_thinking_blocks_survive_two_tool_rounds_via_agent_loop():
    """Vòng 1 và 2 đều có khối thinking; mỗi lượt sau phải gửi lại đúng các khối trước đó, chưa sửa."""
    t1, t2 = thinking("sig-A"), thinking("sig-B", "tóm tắt")
    c, sdk = make(
        reply([t1, tool_use("u1", "echo__say", n=1)], stop="tool_use"),
        reply([t2, tool_use("u2", "echo__say", n=2)], stop="tool_use"),
        reply([text("xong")]),
    )
    # Không dùng AgentLoop đầy đủ (cần nhiều dependency): lặp tay đúng như loop.py gắn lại provider_blocks.
    history: list[Message] = [Message(role="system", content="S"), Message(role="user", content="go")]
    for _ in range(3):
        res = c.generate(history, tools=[{"name": "echo.say", "description": "", "parameters": {"type": "object"}}])
        history.append(
            Message(
                role="assistant",
                content=res.content or "",
                tool_calls=res.tool_calls,
                provider_blocks=res.provider_blocks,
            )
        )
        for tc in res.tool_calls:
            history.append(Message(role="tool", content="{}", tool_call_id=tc.id, name=tc.name))
    third = sdk.calls[2]["messages"]
    assistants = [m for m in third if m["role"] == "assistant"]
    assert assistants[0]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig-A"}
    assert assistants[1]["content"][0] == {"type": "thinking", "thinking": "tóm tắt", "signature": "sig-B"}
    assert assistants[1]["content"][1]["type"] == "tool_use"
    # lượt 2 chỉ chứa thinking của vòng 1
    second = [m for m in sdk.calls[1]["messages"] if m["role"] == "assistant"]
    assert len(second) == 1 and second[0]["content"][0]["signature"] == "sig-A"


def test_agent_loop_carries_provider_blocks_into_next_request_but_not_trace():
    blocks = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "tool_use", "id": "c1", "name": "get_x"}]
    seen: list[list[Message]] = []

    class Llm:
        model, provider = "m", "p"

        def generate(self, messages, tools=None):  # chữ ký cũ, không có effort
            seen.append(list(messages))
            if len(seen) == 1:
                return LLMResponse(tool_calls=[ToolCall(id="c1", name="get_x", args={})], provider_blocks=blocks)
            return LLMResponse(content="xong")

    spans: list[dict[str, Any]] = []

    class Tracer:
        def span(self, **record):
            spans.append(record)

    cfg = LoopConfig(agent="t", allowed_tools=frozenset({"get_x"}))
    res = AgentLoop(Llm(), _Registry(), cfg, tracer=Tracer()).run("làm đi")
    assert res.answer == "xong"
    assistant = [m for m in seen[1] if m.role == "assistant"][0]
    assert assistant.provider_blocks == blocks
    assert "thinking" not in repr(spans) and "provider_blocks" not in repr(spans)


# -- effort, max_tokens, cắt, từ chối --------------------------------------------


@pytest.mark.parametrize(
    "effort,expected_effort,expected_max",
    [("off", "low", 4096), ("low", "low", 4096), ("medium", "medium", 8192), ("high", "high", 8192)],
)
def test_effort_mapping(effort, expected_effort, expected_max):
    c, sdk = make(reply([text("a")]))
    c.generate([Message(role="user", content="q")], effort=effort)
    assert sdk.calls[0]["output_config"] == {"effort": expected_effort}
    assert sdk.calls[0]["max_tokens"] == expected_max


def test_default_effort_is_low():
    c, sdk = make(reply([text("a")]))
    c.generate([Message(role="user", content="q")])
    assert sdk.calls[0]["output_config"] == {"effort": "low"} and sdk.calls[0]["max_tokens"] == 4096


def test_truncated_retries_once_with_double_then_succeeds():
    c, sdk = make(reply([thinking()], stop="max_tokens", out=4096), reply([text("đủ")], out=100))
    res = c.generate([Message(role="user", content="q")])
    assert [x["max_tokens"] for x in sdk.calls] == [4096, 8192]
    assert res.content == "đủ"
    assert res.usage.tokens_out == 4196  # cộng cả lượt bị cắt vì đã tốn tiền


def test_truncated_twice_raises_typed_error_with_usage():
    c, sdk = make(reply([thinking()], stop="max_tokens", out=10), reply([thinking()], stop="max_tokens", out=20))
    with pytest.raises(LLMTruncatedError) as ei:
        c.generate([Message(role="user", content="q")], effort="medium")
    assert [x["max_tokens"] for x in sdk.calls] == [8192, 16384]
    assert ei.value.usage is not None and ei.value.usage.tokens_out == 30


def test_refusal_raises_not_returned_as_answer():
    c, sdk = make(reply([text("xin lỗi")], stop="refusal"))
    with pytest.raises(LLMRefusalError):
        c.generate([Message(role="user", content="q")])
    assert len(sdk.calls) == 1  # không thử lại


# -- usage và giá ----------------------------------------------------------------


def test_usage_tokens_in_includes_cache_read_and_write():
    c, _ = make(reply([text("a")], inp=100, out=50, read=1000, write=200))
    u = c.generate([Message(role="user", content="q")]).usage
    assert (u.tokens_in, u.cached_tokens, u.cache_write_tokens, u.tokens_out) == (1300, 1000, 200, 50)
    # 100*0.10 + 1000*0.01 + 200*0.125 + 50*0.50 = 10 + 10 + 25 + 25 = 70 (đơn vị: USD/1e6)
    assert u.cost_usd == pytest.approx(70 / 1_000_000)


def test_haiku_price_threshold_at_100000_and_100001():
    # Đúng 100.000 token (kể cả cache): bậc thấp, cả lượt
    at = calculate_cost(
        "claude-haiku-5-5", 100_000, 1_000_000, cached_tokens=40_000, cache_write_tokens=10_000, provider="anthropic"
    )
    # 50k*0.10 + 40k*0.01 + 10k*0.125 + 1M*0.50 = 0.005 + 0.0004 + 0.00125 + 0.5 = 0.50665
    assert at == pytest.approx(0.50665)
    over = calculate_cost(
        "claude-haiku-5-5", 100_001, 1_000_000, cached_tokens=40_000, cache_write_tokens=10_000, provider="anthropic"
    )
    # bậc cao: 50_001*0.50 + 40k*0.05 + 10k*0.625 + 1M*2.50 (đơn vị USD/1e6)
    assert over == pytest.approx((50_001 * 0.50 + 40_000 * 0.05 + 10_000 * 0.625) / 1e6 + 2.50)
    assert over > at * 4


def test_haiku_threshold_counts_cached_tokens():
    # Chỉ 1 token không cache nhưng tổng 100.001 nhờ phần đọc cache: vẫn bậc cao
    cost = calculate_cost("claude-haiku-5-5", 100_001, 0, cached_tokens=100_000, provider="anthropic")
    assert cost == pytest.approx((1 * 0.50 + 100_000 * 0.05) / 1e6, abs=1e-6)  # làm tròn 6 số lẻ


def test_env_price_override_still_wins_over_haiku_table(monkeypatch):
    monkeypatch.setenv("LLM_PRICE_IN", "1.0")
    monkeypatch.setenv("LLM_PRICE_OUT", "2.0")
    assert calculate_cost("claude-haiku-5-5", 1_000_000, 1_000_000, provider="anthropic") == pytest.approx(3.0)
    monkeypatch.setenv("LLM_PRICE_CACHE_WRITE", "4.0")
    assert calculate_cost(
        "claude-haiku-5-5", 1_000_000, 0, cache_write_tokens=1_000_000, provider="anthropic"
    ) == pytest.approx(4.0)


def test_usage_add_accumulates_cache_write_tokens():
    u = Usage(tokens_in=1, cache_write_tokens=2)
    u.add(Usage(tokens_in=1, cache_write_tokens=3))
    assert u.cache_write_tokens == 5 and u.tokens_in == 2


# -- Qwen / DashScope và client OpenAI -------------------------------------------


def _openai_with_mock(provider: str, base_url: str | None = None, **kw):
    with patch("openai.OpenAI") as ctor:
        client = OpenAILLMClient(model="qwen3.8-flash", api_key="k", base_url=base_url, provider=provider, **kw)
    mock = MagicMock()
    mock.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content="ok", tool_calls=None))],
        usage=MagicMock(prompt_tokens=1, completion_tokens=1, prompt_tokens_details=None),
    )
    client.client = mock
    return client, mock, ctor


def test_is_dashscope_by_provider_or_host():
    assert is_dashscope("dashscope")
    assert is_dashscope("openai", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
    assert is_dashscope("openai", "https://ws-1.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1")
    assert not is_dashscope("openai", "https://api.openai.com/v1")
    assert not is_dashscope("openai", "https://evilaliyuncs.com.example.org/v1")
    assert not is_dashscope("openai", None)


@pytest.mark.parametrize(
    "provider,base_url",
    [("dashscope", None), ("openai", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")],
)
def test_qwen_effort_to_thinking(provider, base_url):
    c, mock, _ = _openai_with_mock(provider, base_url)
    expected = {
        "off": {"enable_thinking": False},
        "low": {"enable_thinking": False},
        "medium": {"enable_thinking": True, "thinking_budget": 1024},
        "high": {"enable_thinking": True, "thinking_budget": 2048},
    }
    msgs = [Message(role="user", content="q")]
    c.generate(msgs)  # mặc định low
    assert mock.chat.completions.create.call_args.kwargs["extra_body"] == expected["low"]
    for effort, body in expected.items():
        c.generate(msgs, effort=effort)
        assert mock.chat.completions.create.call_args.kwargs["extra_body"] == body


def test_qwen_never_sends_reasoning_effort_with_thinking_budget(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "high")
    c, mock, _ = _openai_with_mock("dashscope")
    c.generate([Message(role="user", content="q")], effort="medium")
    kw = mock.chat.completions.create.call_args.kwargs
    assert "reasoning_effort" not in kw and kw["extra_body"]["thinking_budget"] == 1024


def test_non_dashscope_openai_gets_no_thinking_params():
    c, mock, _ = _openai_with_mock("openai", "https://api.openai.com/v1")
    c.generate([Message(role="user", content="q")], effort="high")
    assert "extra_body" not in mock.chat.completions.create.call_args.kwargs


def test_openai_client_timeout_and_retries_and_ignores_provider_blocks():
    c, mock, ctor = _openai_with_mock("openai")
    assert ctor.call_args.kwargs["timeout"] == 60.0 and ctor.call_args.kwargs["max_retries"] == 2
    c.generate([Message(role="assistant", content="x", provider_blocks=[{"type": "thinking"}])])
    sent = mock.chat.completions.create.call_args.kwargs["messages"][0]
    assert "provider_blocks" not in sent


def test_fake_client_accepts_effort_and_old_signature_callers_still_work():
    fake = FakeLLMClient()
    fake.generate([Message(role="user", content="q")])  # nơi gọi cũ: không truyền effort
    fake.generate([Message(role="user", content="q")], effort="high")
    assert [c["effort"] for c in fake.calls] == ["low", "high"]
