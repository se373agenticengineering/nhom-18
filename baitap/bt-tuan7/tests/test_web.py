"""Web API contract tests: real agent loop, fake provider, no network or plugins."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from agent import AgentConfig, LLMResponse, ToolCall, Usage
from web import app as web


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)

    def chat(self, messages, tools):
        return next(self.responses)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    web.SESSIONS.clear()
    monkeypatch.setattr(AgentConfig, "from_env", classmethod(lambda cls: cls()))
    original = web.build_agent

    def build(config, features, session_id):
        agent = original(config, features, session_id)
        agent.client = FakeClient([LLMResponse("done", usage=Usage(20, 3, 5))])
        return agent

    monkeypatch.setattr(web, "build_agent", build)
    with TestClient(web.app) as test_client:
        yield test_client
    web.SESSIONS.clear()


def create(client, **body):
    response = client.post("/api/sessions", json=body)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(frame.removeprefix("data: "))
            for frame in response.text.strip().split("\n\n")]


def test_create_and_stream_real_tool_loop(client):
    sid = create(client, model="fake", context_limit=4096)
    agent = web.SESSIONS[sid].agent

    @agent.registry.tool()
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    agent.client = FakeClient([
        LLMResponse("", [ToolCall("call1", "add", {"a": 2, "b": 3})], Usage(10, 2)),
        LLMResponse("5", usage=Usage(15, 3)),
    ])
    response = client.post(f"/api/sessions/{sid}/chat", json={"message": "2+3?"})
    events = frames(response)
    assert [e["type"] for e in events] == [
        "llm_call", "llm_response", "tool_call", "tool_result", "llm_call", "llm_response", "final"]
    assert events[3]["data"]["result"] == "5"
    assert events[-1]["data"]["content"] == "5"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    state = client.get(f"/api/sessions/{sid}/state").json()
    assert state["usage_total"]["prompt_tokens"] == 25
    assert state["last_usage"]["prompt_tokens"] == 15
    assert state["context_limit"] == 4096


def test_credentials_redacted_from_events_state_and_validation(client, caplog):
    secret = 'private-"key\\with-newline\nvalue'
    sid = create(client, api_key=secret)
    web.SESSIONS[sid].agent.client = FakeClient([LLMResponse(secret)])
    response = client.post(f"/api/sessions/{sid}/chat", json={"message": secret})
    assert frames(response)[-1]["data"]["content"] == "[REDACTED]"
    state = client.get(f"/api/sessions/{sid}/state")
    assert "api_key" not in state.text
    assert secret not in str(state.json())
    assert "[REDACTED]" in state.text
    invalid = client.post("/api/sessions", json={"api_key": secret, "context_limit": 1})
    assert invalid.status_code == 422
    assert "input" not in invalid.text
    assert secret not in str(invalid.json())
    assert secret not in caplog.text


@pytest.mark.parametrize("feature", ["memory", "compaction", "codemode", "native_log_tools"])
def test_missing_plugin_creation_is_clear_and_does_not_break_core(client, monkeypatch, feature):
    original = web.build_agent

    def unavailable(config, features, session_id):
        if getattr(features, feature):
            raise NotImplementedError("sensitive-provider-detail")
        return original(config, features, session_id)

    monkeypatch.setattr(web, "build_agent", unavailable)
    response = client.post("/api/sessions", json={"features": {feature: True}})
    assert response.status_code == 400
    assert feature in response.text
    assert "sensitive-provider-detail" not in response.text
    create(client)


def test_compact_without_plugin_releases_lock(client):
    sid = create(client)
    assert client.post(f"/api/sessions/{sid}/compact").status_code == 400
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200


def test_concurrent_chat_is_rejected_without_blocking(client):
    sid = create(client)
    entered, release = threading.Event(), threading.Event()

    class BlockingClient:
        def chat(self, messages, tools):
            entered.set()
            assert release.wait(10), "test did not release provider"
            return LLMResponse("done")

    web.SESSIONS[sid].agent.client = BlockingClient()
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, f"/api/sessions/{sid}/chat", json={"message": "first"})
        try:
            assert entered.wait(5), "first chat did not reach provider"
            for suffix, method, body in [
                ("chat", client.post, {"json": {"message": "second"}}),
                ("compact", client.post, {}), ("end", client.post, {}), ("state", client.get, {})]:
                assert method(f"/api/sessions/{sid}/{suffix}", **body).status_code == 409
        finally:
            release.set()
        assert frames(first.result(timeout=10))[-1]["type"] == "final"
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200


def test_mock_plugin_events_compact_and_end(client):
    sid = create(client)
    agent = web.SESSIONS[sid].agent

    class CompactionPlugin:
        def on_session_start(self, agent):
            agent.emit("memory_injected", {"text": "Use PostgreSQL"})

        def compact_now(self, agent):
            agent.emit("compacted", {"checkpoint": {"task": "continue"}, "before": 200, "after": 20})
            return {"before": 200, "after": 20}

        def on_session_end(self, agent):
            agent.emit("memory_extracted", {"count": 1})

    agent.add_plugin(CompactionPlugin())
    events = frames(client.post(f"/api/sessions/{sid}/chat", json={"message": "hello"}))
    assert events[0]["type"] == "memory_injected"
    response = client.post(f"/api/sessions/{sid}/compact")
    assert response.status_code == 200
    assert response.json()["events"][0]["type"] == "compacted"
    state = client.get(f"/api/sessions/{sid}/state").json()
    assert state["memory_injected"] == "Use PostgreSQL"
    assert state["checkpoint"] == {"task": "continue"}
    assert len(state["compactions"]) == 1
    assert client.post(f"/api/sessions/{sid}/end").json()["events"][0]["type"] == "memory_extracted"
    assert client.get(f"/api/sessions/{sid}/state").json()["ended"] is True
    for endpoint in ["end", "compact", "chat"]:
        body = {"json": {"message": "hello"}} if endpoint == "chat" else {}
        assert client.post(f"/api/sessions/{sid}/{endpoint}", **body).status_code == 400
    assert not web.SESSIONS[sid].lock.locked()


def test_plugin_and_stream_failures_release_lock_and_hide_details(client, monkeypatch):
    sid = create(client, api_key="private-key")
    agent = web.SESSIONS[sid].agent

    def fail(*args):
        raise RuntimeError("private-key sensitive-provider-detail")

    monkeypatch.setattr(agent, "run_iter", fail)
    events = frames(client.post(f"/api/sessions/{sid}/chat", json={"message": "hello"}))
    assert events[-1]["type"] == "error"
    assert "private-key" not in str(events)
    assert web.SESSIONS[sid].ended
    assert not web.SESSIONS[sid].lock.locked()
    sid = create(client, api_key="private-key")
    agent = web.SESSIONS[sid].agent
    monkeypatch.setattr(agent, "end_session", fail)
    assert client.post(f"/api/sessions/{sid}/end").status_code == 400
    assert not web.SESSIONS[sid].ended
    assert client.get(f"/api/sessions/{sid}/state").status_code == 200
    monkeypatch.setattr(web, "find_plugin", lambda *args: type("Plugin", (), {"compact_now": fail})())
    assert client.post(f"/api/sessions/{sid}/compact").status_code == 400
    assert not web.SESSIONS[sid].lock.locked()


def test_input_validation_unknown_sessions_and_static(client):
    sid = create(client)
    for message in ["", "   ", None]:
        assert client.post(f"/api/sessions/{sid}/chat", json={"message": message}).status_code == 422
    assert client.post("/api/sessions", json={"tool_mode": "invalid"}).status_code == 422
    assert client.post("/api/sessions", json={"features": {"codemode": True, "native_log_tools": True}}).status_code == 400
    assert client.get("/api/sessions/missing/state").status_code == 404
    for endpoint in ["chat", "compact", "end"]:
        body = {"json": {"message": "hello"}} if endpoint == "chat" else {}
        assert client.post(f"/api/sessions/missing/{endpoint}", **body).status_code == 404
    assert client.get("/").status_code == 200
    for asset in ["app.js", "style.css"]:
        assert client.get(f"/static/{asset}").status_code == 200


def test_memory_stub_returns_recoverable_error(client, monkeypatch):
    from memory.store import MemoryStore

    def unavailable(*args, **kwargs):
        raise NotImplementedError

    monkeypatch.setattr(MemoryStore, "topics", unavailable)
    assert client.get("/api/memory").status_code == 400


@pytest.mark.parametrize("secret", ["n", "t", "content", "prompt_tokens"])
def test_short_keys_preserve_json_types_and_sse_protocol(client, secret):
    sid = create(client, api_key=secret)
    agent = web.SESSIONS[sid].agent
    agent.client = FakeClient([LLMResponse("content " + secret, usage=Usage(20, 3, 5, True))])
    events = frames(client.post(f"/api/sessions/{sid}/chat", json={"message": "test"}))
    assert [event["type"] for event in events] == ["llm_call", "llm_response", "final"]
    assert events[1]["data"]["usage"]["estimated"] is True
    assert events[-1]["data"]["usage_total"]["prompt_tokens"] == 20
    assert "[REDACTED]" in events[-1]["data"]["content"]
    state = client.get(f"/api/sessions/{sid}/state")
    assert state.status_code == 200
    payload = state.json()
    assert payload["checkpoint"] is None
    assert payload["ended"] is False
    assert payload["usage_total"]["estimated"] is True
    assert payload["context_limit"] == 32000
    assert payload["last_usage"]["cached_tokens"] == 5


def test_memory_returns_active_and_superseded_redacting_all_session_keys(client):
    from memory.store import MemoryStore

    create(client, api_key="first-private-key")
    create(client, api_key="second-private-key")
    store = MemoryStore("data/memory.db")
    old = store.add("auth", "method", "JWT first-private-key", "agent", "s1")
    new = store.supersede(old.id, "cookie second-private-key", "easy revoke", "agent", "s2")
    # Overlapping topic names must not duplicate another topic's rows.
    other = store.add("authentication", "method", "cookie", "agent")
    response = client.get("/api/memory")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 3 and {r["id"] for r in rows} == {old.id, new.id, other.id}
    by_id = {row["id"]: row for row in rows}
    assert by_id[old.id]["status"] == "superseded"
    assert by_id[old.id]["superseded_by"] == new.id
    assert by_id[old.id]["reason"] == "easy revoke"
    assert by_id[old.id]["value"] == "JWT [REDACTED]"
    assert by_id[new.id]["value"] == "cookie [REDACTED]"


def test_interrupted_tool_stream_ends_session_and_releases_lock(client):
    sid = create(client)
    session = web.SESSIONS[sid]
    session.agent.client = FakeClient([
        LLMResponse("", [ToolCall("call1", "missing_tool", {})]),
        LLMResponse("done"),
    ])

    async def interrupt():
        response = await web.chat(sid, web.ChatInput(message="use a tool"))
        assert session.lock.locked()
        try:
            async for frame in response.body_iterator:
                event = json.loads(frame.removeprefix("data: "))
                if event["type"] == "tool_result":
                    break
            else:
                pytest.fail("stream never emitted tool_result")
        finally:
            await response.body_iterator.aclose()

    asyncio.run(interrupt())
    assert not session.lock.locked()
    assert session.ended is True
    state = client.get(f"/api/sessions/{sid}/state")
    assert state.status_code == 200
    assert state.json()["ended"] is True
    assert client.post(f"/api/sessions/{sid}/chat", json={"message": "continue"}).status_code == 400


def test_memory_events_across_sessions_without_implementing_plugin(client, monkeypatch):
    """Only exercise the web contract; memory behavior belongs to Person 2."""
    original = web.build_agent
    injected = iter(['No saved conventions', 'auth.method = JWT', 'auth.method = session cookie'])

    class MockMemoryPlugin:
        def __init__(self, text):
            self.text = text

        def on_session_start(self, agent):
            agent.state['memory_injected'] = self.text
            agent.emit('memory_injected', {'text': self.text})

        def on_session_end(self, agent):
            agent.emit('memory_extracted', {'ops': [{'op': 'add', 'topic': 'auth', 'key': 'method', 'value': 'session cookie'}]})

    def build(config, features, session_id):
        assert features.memory is True
        agent = original(config, web.Features(), session_id)
        agent.add_plugin(MockMemoryPlugin(next(injected)))
        return agent

    monkeypatch.setattr(web, 'build_agent', build)
    for expected in ['No saved conventions', 'auth.method = JWT', 'auth.method = session cookie']:
        sid = create(client, features={'memory': True}, api_key='private-memory-key')
        events = frames(client.post(f'/api/sessions/{sid}/chat', json={'message': 'demo'}))
        assert events[0] == {'type': 'memory_injected', 'data': {'text': expected}}
        assert events[-1]['type'] == 'final'
        state = client.get(f'/api/sessions/{sid}/state').json()
        assert state['memory_injected'] == expected
        assert 'api_key' not in state
        ended = client.post(f'/api/sessions/{sid}/end').json()
        assert ended['events'][0]['type'] == 'memory_extracted'
        assert ended['events'][0]['data']['ops'][0]['value'] == 'session cookie'


def test_memory_store_unavailable_is_recoverable(client, monkeypatch):
    import memory.store

    def unavailable(*args, **kwargs):
        raise NotImplementedError

    monkeypatch.setattr(memory.store, 'MemoryStore', unavailable)
    response = client.post('/api/sessions', json={'features': {'memory': True}})
    assert response.status_code == 400
    assert 'memory' in response.text
    assert client.get('/api/memory').status_code == 400
    sid = create(client)
    assert frames(client.post(f'/api/sessions/{sid}/chat', json={'message': 'hello'}))[-1]['type'] == 'final'


@pytest.mark.parametrize('tool_mode', ['native', 'prompt'])
def test_real_memory_plugin_web_demo(client, monkeypatch, tmp_path, tool_mode):
    """Actual merged memory plugin/store; only the external LLM is fake."""
    from scripts.demo_web_memory import collect
    from memory.store import MemoryStore

    original = web.build_agent
    conventions = [('stack', 'database', 'PostgreSQL'), ('stack', 'language', 'TypeScript'),
                   ('api', 'style', 'REST'), ('api', 'naming', 'snake_case'),
                   ('api', 'versioning', '/v1'), ('auth', 'method', 'JWT')]
    session_number = 0

    def build(config, features, session_id):
        nonlocal session_number
        session_number += 1
        agent = original(config, features, session_id)
        extraction = LLMResponse('{"ops": []}')
        if session_number == 1:
            calls = [ToolCall(f'write-{i}', 'memory_write', dict(zip(('topic', 'key', 'value'), item))) for i, item in enumerate(conventions)]
            responses = [LLMResponse('', calls), LLMResponse('Saved conventions'), extraction]
        elif session_number == 2:
            responses = [LLMResponse('Endpoint follows conventions'), extraction]
        elif session_number == 3:
            old = MemoryStore('data/memory.db').active('auth')[0]
            responses = [LLMResponse('', [ToolCall('search', 'memory_search', {'query': 'auth'})]),
                         LLMResponse('', [ToolCall('replace', 'memory_supersede', {'old_id': old.id, 'value': 'session cookie', 'reason': 'easy revoke'})]),
                         LLMResponse('Updated auth'), extraction]
        else:
            responses = [LLMResponse('Cookie middleware'),
                         LLMResponse('', [ToolCall('read', 'memory_read', {'topic': 'auth'})]),
                         LLMResponse('Previously JWT; changed for easy revoke'), extraction]
        agent.client = FakeClient(responses)
        return agent

    monkeypatch.setattr(web, 'build_agent', build)
    summary = collect(client, tmp_path / 'evidence', tool_mode=tool_mode)
    assert summary['status'] == 'passed', summary
    assert len(list((tmp_path / 'evidence').glob('step-*.json'))) == 5
    assert len(web.SESSIONS) == 4 and all(s.ended for s in web.SESSIONS.values())
    assert len(MemoryStore('data/memory.db').active('auth')) == 1


def test_web_disables_environment_transcripts(client, monkeypatch, tmp_path):
    monkeypatch.setattr(AgentConfig, 'from_env', classmethod(lambda cls: cls(log_dir=str(tmp_path / 'transcripts'))))
    sid = create(client, api_key='never-write-this-key')
    assert web.SESSIONS[sid].agent.transcript is None
    client.post(f'/api/sessions/{sid}/chat', json={'message': 'never-write-this-key'})
    assert not (tmp_path / 'transcripts').exists()


def test_gemini_prompt_transport_preserves_memory_and_tool_instructions():
    from web.provider import GeminiWebClient
    from agent.tools import ToolRegistry

    registry = ToolRegistry()

    @registry.tool()
    def lookup(query: str) -> str:
        """Lookup a convention."""
        return query

    provider = GeminiWebClient(AgentConfig(tool_mode='prompt'))
    history = [{'role': 'system', 'content': 'MEMORY: database=PostgreSQL'},
               {'role': 'user', 'content': 'write endpoint'}]
    messages, kwargs = provider._request(history, registry.schemas())
    assert len([m for m in messages if m['role'] == 'system']) == 1
    assert 'MEMORY: database=PostgreSQL' in messages[0]['content']
    assert 'lookup' in messages[0]['content'] and 'arguments' in messages[0]['content']
    assert messages[1:] == history[1:] and 'tools' not in kwargs
    assert history[0]['content'] == 'MEMORY: database=PostgreSQL'


def test_credentials_used_as_tool_argument_names_are_redacted(client):
    secret = "private-property-key"
    sid = create(client, api_key=secret)
    web.SESSIONS[sid].agent.client = FakeClient([
        LLMResponse("", [ToolCall("call", "missing", {secret: "value"})]),
        LLMResponse("done"),
    ])
    response = client.post(f"/api/sessions/{sid}/chat", json={"message": "hello"})
    assert secret not in response.text
    assert frames(response)[2]["data"]["arguments"] == {"[REDACTED]": "value"}
    assert secret not in client.get(f"/api/sessions/{sid}/state").text


def test_hook_failure_with_unmatched_tool_call_closes_session(client):
    sid = create(client)
    agent = web.SESSIONS[sid].agent

    class FailingHook:
        def after_tool_call(self, agent, call, result):
            raise RuntimeError("provider detail")

    agent.add_plugin(FailingHook())
    agent.client = FakeClient([LLMResponse("", [ToolCall("call", "missing", {})])])
    events = frames(client.post(f"/api/sessions/{sid}/chat", json={"message": "hello"}))
    assert events[-1]["type"] == "error"
    assert web.SESSIONS[sid].ended
    assert not web.SESSIONS[sid].lock.locked()
    assert client.post(f"/api/sessions/{sid}/chat", json={"message": "continue"}).status_code == 400


def test_memory_extractor_exception_does_not_log_credentials(client, caplog):
    secret = "private-logged-credential"
    sid = create(client, api_key=secret, features={"memory": True})

    class FailingClient:
        def chat(self, messages, tools):
            raise RuntimeError("invalid credential " + secret)

    web.SESSIONS[sid].agent.client = FailingClient()
    response = client.post(f"/api/sessions/{sid}/end")
    assert response.status_code == 200
    assert "[REDACTED]" in caplog.text
    assert secret not in caplog.text
    assert secret not in response.text


@pytest.mark.parametrize("secret", ["private-access-key", "s"])
def test_log_redaction_preserves_uvicorn_access_formatter(client, secret):
    import logging
    from uvicorn.logging import AccessFormatter

    create(client, api_key=secret)
    record = logging.getLogRecordFactory()(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1234", "GET", "/test?credential=" + secret, "1.1", 200), None)
    assert len(record.args) == 5
    assert record.args[-1] == 200
    formatted = AccessFormatter(fmt="%(message)s", use_colors=False).format(record)
    assert "[REDACTED]" in formatted
    if len(secret) > 1:
        assert secret not in formatted


def test_real_compaction_plugin_checkpoint_and_resume_via_web(client):
    """Merged B1 plugin via HTTP; only the checkpoint provider is fake."""
    from context.compactor import check_tool_pairs

    sid = create(client, features={"compaction": True})
    agent = web.SESSIONS[sid].agent
    for _ in range(4):
        agent.history.extend([{"role": "user", "content": "investigate " * 1000},
                              {"role": "assistant", "content": "working " * 1000}])
    agent.client = FakeClient([LLMResponse(json.dumps({
        "goal": "fix refresh race", "current_state": "TTL failed",
        "next_action": "serialize refresh", "constraints": ["keep API compatible"],
    })), LLMResponse("continue with serialize refresh", usage=Usage(400, 10))])
    compacted = client.post(f"/api/sessions/{sid}/compact")
    assert compacted.status_code == 200
    event = compacted.json()["events"][0]
    assert event["type"] == "compacted"
    assert event["data"]["tokens_after"] < event["data"]["tokens_before"]
    state = client.get(f"/api/sessions/{sid}/state").json()
    assert "fix refresh race" in state["checkpoint"]
    assert state["compactions"] == [event["data"]]
    assert check_tool_pairs(state["history"]) == []
    events = frames(client.post(f"/api/sessions/{sid}/chat", json={"message": "continue"}))
    assert events[-1]["type"] == "final"
    assert "serialize refresh" in events[-1]["data"]["content"]


@pytest.mark.parametrize("hint,expected_calls", [("Please retry in 2.5s.", 3),
                                                ("Daily quota exhausted", 1),
                                                ("Please retry in 600s.", 1)])
def test_gemini_rate_limit_retry_is_bounded_and_offline(monkeypatch, hint, expected_calls):
    import httpx
    from openai import RateLimitError
    from web import provider

    calls, sleeps = [], []

    def limited(self, messages, tools):
        calls.append(1)
        raise RateLimitError(hint, response=httpx.Response(429, request=httpx.Request("POST", "https://example.test")), body={})

    monkeypatch.setattr(provider.OpenAICompatClient, "chat", limited)
    monkeypatch.setattr(provider.time, "sleep", sleeps.append)
    with pytest.raises(RateLimitError):
        provider.GeminiWebClient(AgentConfig()).chat([{"role": "user", "content": "hi"}], [])
    assert len(calls) == expected_calls
    assert sleeps == ([3.5, 3.5] if expected_calls == 3 else [])
