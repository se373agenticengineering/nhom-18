
import json

import pytest

from agent.tools import ToolRegistry
from memory.extractor import MemoryOp, extract_ops, apply_ops
from memory.plugin import MemoryPlugin
from memory.render import render_index, render_topic, export
from memory.store import MemoryStore


# ============================================================
# Fake clients: khong goi API that
# ============================================================

class FakeClient:
    def __init__(self, content):
        self.content = content
        self.calls = 0

    def chat(self, messages, tools=None):
        self.calls += 1
        return {"content": self.content}


class PluginFakeClient:
    def __init__(self, content='{"ops": []}'):
        self.content = content
        self.calls = 0

    def chat(self, messages, tools=None):
        self.calls += 1
        return {"content": self.content}


def make_fake_agent(client=None):
    from types import SimpleNamespace

    agent = SimpleNamespace(
        session_id="plugin-test-session",
        client=client or PluginFakeClient(),
        history=[
            {
                "role": "system",
                "content": "You are a project assistant.",
            },
            {
                "role": "user",
                "content": "Hello",
            },
        ],
        state={},
        events=[],
    )

    agent.emit = lambda event_type, data: agent.events.append(
        (event_type, data)
    )
    return agent


# ============================================================
# 1. SQLite Store
# ============================================================

def test_store_add_creates_active_memory(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    item = store.add(
        "stack",
        "database",
        "PostgreSQL",
        source="agent",
        session_id="session-1",
    )

    assert item.id > 0
    assert item.topic == "stack"
    assert item.key == "database"
    assert item.value == "PostgreSQL"
    assert item.status == "active"
    assert item.source == "agent"
    assert item.session_id == "session-1"


def test_store_duplicate_does_not_create_record(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    first = store.add(
        "stack", "database", "PostgreSQL",
        source="agent", session_id="session-1",
    )
    second = store.add(
        "stack", "database", "PostgreSQL",
        source="agent", session_id="session-2",
    )

    assert second.id == first.id
    assert len(store.history("stack", "database")) == 1


def test_store_changed_value_supersedes_old_record(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    old = store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )
    new = store.add(
        "auth", "method", "session cookie",
        source="agent", session_id="session-2",
    )

    old_after = store.get(old.id)

    assert old_after is not None
    assert old_after.status == "superseded"
    assert old_after.superseded_by == new.id
    assert old_after.reason == "updated"

    assert new.status == "active"
    assert new.value == "session cookie"
    assert len(store.active("auth")) == 1
    assert len(store.history("auth", "method")) == 2


def test_store_supersede_unknown_id_raises_error(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    with pytest.raises(ValueError):
        store.supersede(
            old_id=999999,
            new_value="session cookie",
            reason="test",
            source="agent",
        )


def test_store_supersede_already_superseded_id_raises_error(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    old = store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )
    store.add(
        "auth", "method", "session cookie",
        source="agent", session_id="session-2",
    )

    with pytest.raises(ValueError):
        store.supersede(
            old_id=old.id,
            new_value="OAuth",
            reason="test",
            source="agent",
        )

    assert len(store.history("auth", "method")) == 2


# ============================================================
# 2. Markdown rendering
# ============================================================

def test_render_index_excludes_superseded_value(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )
    store.add(
        "auth", "method", "session cookie",
        source="agent", session_id="session-2",
    )

    index = render_index(store)

    assert "session cookie" in index
    assert "JWT" not in index


def test_render_index_never_exceeds_2000_characters(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    for number in range(40):
        store.add(
            f"topic{number:02d}",
            "setting",
            "x" * 100,
            source="agent",
            session_id="session-test",
        )

    index = render_index(store)

    assert len(index) <= 2000


def test_render_topic_contains_current_and_old_values(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    old = store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )
    new = store.add(
        "auth", "method", "session cookie",
        source="agent", session_id="session-2",
    )

    topic_text = render_topic(store, "auth")

    assert "session cookie" in topic_text
    assert "JWT" in topic_text
    assert str(old.id) in topic_text
    assert str(new.id) in topic_text
    assert "superseded" in topic_text
    assert "updated" in topic_text


def test_export_creates_markdown_files(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )

    output_dir = tmp_path / "memory_md"
    written = export(store, output_dir)

    assert (output_dir / "MEMORY.md").exists()
    assert (output_dir / "memory" / "auth.md").exists()
    assert len(written) == 2

    index = (output_dir / "MEMORY.md").read_text(encoding="utf-8")
    assert "JWT" in index


# ============================================================
# 3. Extractor
# ============================================================

def test_extract_valid_json(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    client = FakeClient(json.dumps({
        "ops": [{
            "op": "add",
            "topic": "stack",
            "key": "database",
            "value": "PostgreSQL",
        }]
    }))

    ops = extract_ops(client, [], store)

    assert len(ops) == 1
    assert ops[0].op == "add"
    assert ops[0].topic == "stack"
    assert ops[0].key == "database"
    assert ops[0].value == "PostgreSQL"
    assert client.calls == 1


def test_extract_invalid_json_returns_empty(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    client = FakeClient("this is not JSON")

    ops = extract_ops(client, [], store)

    assert ops == []
    assert store.active() == []
    assert client.calls == 1


def test_apply_ops_records_extractor_source(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    ops = [
        MemoryOp(
            op="add",
            topic="stack",
            key="database",
            value="PostgreSQL",
        )
    ]

    ids = apply_ops(store, ops, session_id="session-test")

    assert len(ids) == 1

    item = store.get(ids[0])
    assert item is not None
    assert item.source == "extractor"
    assert item.session_id == "session-test"
    assert item.value == "PostgreSQL"


def test_apply_duplicate_does_not_create_record(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    store.add(
        "stack", "database", "PostgreSQL",
        source="agent", session_id="session-1",
    )

    ops = [
        MemoryOp(
            op="add",
            topic="stack",
            key="database",
            value="PostgreSQL",
        )
    ]

    ids = apply_ops(store, ops, session_id="session-2")

    assert ids == []
    assert len(store.history("stack", "database")) == 1


def test_apply_invalid_supersede_id_is_safe(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    ops = [
        MemoryOp(
            op="supersede",
            old_id=999999,
            value="session cookie",
            reason="test",
        )
    ]

    ids = apply_ops(store, ops, session_id="session-test")

    assert ids == []
    assert store.active() == []


def test_apply_already_superseded_id_is_safe(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    old = store.add(
        "auth", "method", "JWT",
        source="agent", session_id="session-1",
    )
    store.add(
        "auth", "method", "session cookie",
        source="agent", session_id="session-2",
    )

    ops = [
        MemoryOp(
            op="supersede",
            old_id=old.id,
            value="OAuth",
            reason="test",
        )
    ]

    ids = apply_ops(store, ops, session_id="session-3")

    assert ids == []
    assert len(store.history("auth", "method")) == 2


def test_extractor_recovers_memory_when_agent_did_not_call_tool(tmp_path):
    client = FakeClient(json.dumps({
        "ops": [{
            "op": "add",
            "topic": "stack",
            "key": "database",
            "value": "PostgreSQL",
        }]
    }))

    store = MemoryStore(tmp_path / "memory.db")
    plugin = MemoryPlugin(
        store,
        extractor_client=client,
        md_dir=str(tmp_path / "memory_md"),
        run_extractor=True,
    )

    agent = make_fake_agent(client)
    agent.session_id = "extractor-fallback-test"
    agent.history = [
        {"role": "system", "content": "System"},
        {
            "role": "user",
            "content": "The project database is PostgreSQL.",
        },
        {"role": "assistant", "content": "Understood."},
    ]

    # Khong dang ky hoac goi memory_write trong test nay.
    plugin.on_session_end(agent)

    items = store.active("stack")

    assert len(items) == 1
    assert items[0].key == "database"
    assert items[0].value == "PostgreSQL"
    assert items[0].source == "extractor"
    assert items[0].session_id == "extractor-fallback-test"

    assert any(
        name == "memory_extracted"
        for name, _ in agent.events
    )


# ============================================================
# 4. MemoryPlugin
# ============================================================

def test_plugin_registers_four_tools(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    plugin = MemoryPlugin(store, run_extractor=False)
    registry = ToolRegistry()

    plugin.tools(registry)

    assert set(registry.names()) == {
        "memory_write",
        "memory_supersede",
        "memory_search",
        "memory_read",
    }


def test_plugin_injects_memory_and_emits_event(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")

    store.add(
        "auth", "method", "JWT",
        source="agent", session_id="seed",
    )

    plugin = MemoryPlugin(store, run_extractor=False)
    agent = make_fake_agent()

    plugin.on_session_start(agent)

    injected = agent.state["memory_injected"]

    assert "JWT" in injected
    assert "auth" in injected
    assert agent.history[0]["content"] == injected
    assert agent.events[0][0] == "memory_injected"
    assert agent.events[0][1]["text"] == injected


def test_memory_write_tool_uses_agent_source_and_session(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    plugin = MemoryPlugin(store, run_extractor=False)
    agent = make_fake_agent()

    plugin.on_session_start(agent)

    registry = ToolRegistry()
    plugin.tools(registry)

    result = registry.execute(
        "memory_write",
        {
            "topic": "stack",
            "key": "database",
            "value": "PostgreSQL",
        },
    )

    assert result.startswith("saved #")

    item = store.active("stack")[0]
    assert item.value == "PostgreSQL"
    assert item.source == "agent"
    assert item.session_id == agent.session_id


def test_plugin_session_end_extracts_and_emits(tmp_path):
    client = PluginFakeClient(json.dumps({
        "ops": [{
            "op": "add",
            "topic": "api",
            "key": "style",
            "value": "REST",
        }]
    }))

    store = MemoryStore(tmp_path / "memory.db")
    plugin = MemoryPlugin(
        store,
        extractor_client=client,
        md_dir=str(tmp_path / "memory_md"),
        run_extractor=True,
    )

    agent = make_fake_agent(client)
    plugin.on_session_end(agent)

    items = store.active("api")
    assert len(items) == 1

    item = items[0]
    assert item.value == "REST"
    assert item.source == "extractor"
    assert item.session_id == agent.session_id
    assert client.calls == 1

    event = next(
        data for name, data in agent.events
        if name == "memory_extracted"
    )

    assert event["created_ids"] == [item.id]
    assert (tmp_path / "memory_md" / "MEMORY.md").exists()
