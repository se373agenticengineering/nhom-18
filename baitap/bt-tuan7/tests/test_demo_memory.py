"""Verify the standalone demo uses the real plugin and the selected database."""
import json

from agent import AgentConfig, LLMResponse, ToolCall
from agent.factory import build_agent
from memory.store import MemoryStore
from scripts import demo_memory


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)

    def chat(self, messages, tools):
        return next(self.responses)


def test_direct_demo_custom_database_and_four_agents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = MemoryStore('data/memory.db')
    sentinel = original.add('keep', 'key', 'untouched', 'user')
    selected = tmp_path / 'demo' / 'custom.db'
    agents = []

    def builder(config, features):
        agent = build_agent(config, features)
        agents.append(agent)
        extraction = LLMResponse('{"ops":[]}')
        if len(agents) == 1:
            items = [('stack', 'database', 'PostgreSQL'), ('stack', 'language', 'TypeScript'),
                     ('api', 'style', 'REST'), ('api', 'naming', 'snake_case'),
                     ('api', 'prefix', '/v1'), ('auth', 'method', 'JWT')]
            calls = [ToolCall(str(i), 'memory_write', dict(zip(('topic', 'key', 'value'), item))) for i, item in enumerate(items)]
            responses = [LLMResponse('', calls), LLMResponse('saved'), extraction]
        elif len(agents) == 2:
            responses = [LLMResponse('TypeScript /v1/users'), extraction]
        elif len(agents) == 3:
            old = MemoryStore(selected).active('auth')[0]
            responses = [LLMResponse('', [ToolCall('replace', 'memory_supersede',
                         {'old_id': old.id, 'value': 'session cookie', 'reason': 'easy revoke'})]), LLMResponse('updated'), extraction]
        else:
            responses = [LLMResponse('cookie middleware'), LLMResponse('', [ToolCall('read', 'memory_read', {'topic': 'auth'})]),
                         LLMResponse('JWT changed for easy revoke'), extraction]
        agent.client = FakeClient(responses)
        return agent

    summary = demo_memory.run_demo(selected, AgentConfig(), tmp_path / 'out', agent_builder=builder)
    assert summary['status'] == 'passed'
    assert len({a.session_id for a in agents}) == 4
    assert original.active() == [sentinel]
    assert len(list((tmp_path / 'out').glob('step-*.json'))) == 5
    assert (selected.parent / 'custom_md/memory/auth.md').exists()
    assert MemoryStore(selected).active('auth')[0].value == 'session cookie'
    records = [json.loads(p.read_text(encoding='utf-8')) for p in sorted((tmp_path / 'out').glob('step-*.json'))]
    assert records[3]['session_id'] == records[4]['session_id']


def test_reset_only_removes_selected_database(tmp_path, monkeypatch):
    selected = tmp_path / 'demo.db'
    selected.write_text('old database', encoding='utf-8')
    other = tmp_path / 'keep.db'
    other.write_text('keep', encoding='utf-8')
    monkeypatch.setattr(demo_memory.AgentConfig, 'from_env', classmethod(lambda cls: AgentConfig()))

    def run(db, config, out):
        assert not db.exists()
        assert other.read_text(encoding='utf-8') == 'keep'
        return {'status': 'passed'}

    monkeypatch.setattr(demo_memory, 'run_demo', run)
    assert demo_memory.main(['--db', str(selected), '--reset', '--out', str(tmp_path / 'out')]) == 0
