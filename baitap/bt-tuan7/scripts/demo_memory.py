"""Challenge A: five-step, four-session demo directly through build_agent.

No Web server is required. Configure LLM_* via environment/.env; use --reset
only to remove the explicitly selected demo database before a clean run.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.config import AgentConfig
from agent.factory import Features, build_agent, find_plugin
from memory.store import MemoryStore
from scripts.demo_web_memory import PROMPTS, evaluate


def run_demo(db_path: Path, config: AgentConfig, out: Path, *, agent_builder=build_agent) -> dict:
    db_path, out = db_path.resolve(), out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    config = replace(config, log_dir='')

    def clean(value):
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        return text.replace(config.api_key, '[REDACTED]') if config.api_key else text

    def save(path, value):
        path.write_text(clean(value), encoding='utf-8')

    records = []
    # Factory expects <data_dir>/memory.db; keep its initial store temporary so
    # a custom --db never touches the user's default data/memory.db.
    with TemporaryDirectory(prefix='memory-demo-factory-') as factory_dir:
        agent = None
        for index, prompt in enumerate(PROMPTS):
            if index < 4:
                agent = agent_builder(config, Features(memory=True, data_dir=factory_dir))
                plugin = find_plugin(agent, 'MemoryPlugin')
                plugin.store = MemoryStore(db_path)
                plugin.md_dir = str(db_path.with_name(db_path.stem + '_md'))
                if config.tool_mode == 'prompt' and urlparse(config.base_url).hostname == 'generativelanguage.googleapis.com':
                    # Reuse the already-tested transport adaptation; no HTTP
                    # server, memory logic or provider protocol is reimplemented.
                    from web.provider import GeminiWebClient
                    agent.client = GeminiWebClient(config)

            print(f'\n=== STEP {index + 1} / SESSION {agent.session_id} ===', flush=True)
            print(prompt, flush=True)
            events = []
            for event in agent.run_iter(prompt):
                item = {'type': event.type, 'data': event.data}
                events.append(item)
                if event.type in {'memory_injected', 'tool_call', 'tool_result', 'final', 'error'}:
                    print(event.type, clean(event.data), flush=True)
            store = find_plugin(agent, 'MemoryPlugin').store
            record = {'step': index + 1, 'session_id': agent.session_id, 'prompt': prompt,
                      'events': events,
                      'state': {'history': agent.history, 'memory_injected': agent.state.get('memory_injected', ''),
                                'usage_total': asdict(agent.usage_total), 'last_usage': asdict(agent.last_usage)},
                      'memories': [asdict(m) for topic in store.topics()
                                   for m in store.search(topic, include_superseded=True) if m.topic == topic]}
            if index in (0, 1, 2, 4):
                record['end_events'] = [{'type': ev.type, 'data': ev.data} for ev in agent.end_session()]
                # Include any extractor writes in the printed final table.
                record['memories'] = [asdict(m) for topic in store.topics()
                                      for m in store.search(topic, include_superseded=True) if m.topic == topic]
                print('end_events', clean(record['end_events']), flush=True)
            print('memories', clean(record['memories']), flush=True)
            save(out / f'step-{index + 1}.json', record)
            records.append(record)
            if not events or events[-1]['type'] != 'final' or any(e['type'] == 'error' for e in events):
                break
    summary = evaluate(records)
    summary.update(model=config.model, tool_mode=config.tool_mode, path='direct build_agent + MemoryPlugin')
    save(out / 'summary.json', summary)
    print('SUMMARY', clean(summary), flush=True)
    return summary


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path('data/demo_memory.db'))
    parser.add_argument('--reset', action='store_true')
    parser.add_argument('--out', type=Path, default=Path('reports/demo_output/memory-direct'))
    parser.add_argument('--model')
    parser.add_argument('--tool-mode', choices=['native', 'prompt'])
    args = parser.parse_args(argv)
    if args.reset:
        args.db.resolve().unlink(missing_ok=True)
    config = AgentConfig.from_env().with_(model=args.model, tool_mode=args.tool_mode)
    summary = run_demo(args.db, config, args.out)
    return 0 if summary['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
