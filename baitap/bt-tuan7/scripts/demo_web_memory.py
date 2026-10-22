"""Person 5: collect Challenge A evidence through the running Web API.

The server owns credentials and the memory plugin. This script only calls its
public endpoints; it does not implement memory or alter/reset the database.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

PROMPTS = [
    "Dự án dùng PostgreSQL, TypeScript. API REST, JSON field snake_case, prefix /v1. Auth dùng JWT. Hãy lưu đủ các quy ước đã chốt vào memory.",
    "Viết endpoint lấy danh sách user, kèm schema bảng. Tuân thủ quy ước dự án đã lưu.",
    "Đổi auth sang session cookie để dễ revoke. Dùng memory_search tìm quy ước auth hiện hành rồi memory_supersede bản JWT, ghi lý do thay đổi.",
    "Viết middleware kiểm tra đăng nhập theo quy ước dự án hiện hành.",
    "Trước đây auth dùng gì, vì sao đổi? Đọc memory chi tiết của chủ đề auth để kiểm tra lịch sử.",
]


def collect(client, out: Path, model: str | None = None, tool_mode: str | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    records = []
    sid = None
    for index, prompt in enumerate(PROMPTS):
        if index < 4:
            body = {'features': {'memory': True}}
            if model:
                body['model'] = model
            if tool_mode:
                body['tool_mode'] = tool_mode
            response = client.post('/api/sessions', json=body)
            response.raise_for_status()
            sid = response.json()['session_id']
        events = []
        with client.stream('POST', f'/api/sessions/{sid}/chat', json={'message': prompt}) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line.startswith('data: '):
                    events.append(json.loads(line[6:]))
        response = client.get(f'/api/sessions/{sid}/state')
        response.raise_for_status()
        state = response.json()
        response = client.get('/api/memory')
        response.raise_for_status()
        memories = response.json()
        record = {'step': index + 1, 'session_id': sid, 'prompt': prompt,
                  'events': events, 'state': state, 'memories': memories}
        if index in (0, 1, 2, 4):
            response = client.post(f'/api/sessions/{sid}/end')
            response.raise_for_status()
            record['end_events'] = response.json()['events']
        records.append(record)
        (out / f'step-{index + 1}.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        if not events or events[-1]['type'] != 'final' or any(e['type'] == 'error' for e in events):
            break
    summary = evaluate(records)
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def evaluate(records: list[dict]) -> dict:
    """Apply the same checks to CLI records or events captured from the live UI."""
    checks = {}
    for record in records:
        events, step = record['events'], record['step']
        checks[f'step_{step}_final'] = bool(events) and events[-1]['type'] == 'final' and not any(e['type'] == 'error' for e in events)
        if 'end_events' in record:
            checks[f'step_{step}_extractor'] = any(
                e['type'] == 'memory_extracted' and not e['data'].get('error')
                for e in record['end_events'])
    if len(records) == 5:
        tools = lambda r: [e['data']['name'] for e in r['events'] if e['type'] == 'tool_call']
        checks['memory_write'] = 'memory_write' in tools(records[0])
        text = records[1]['state']['memory_injected'].lower()
        checks['session_2_conventions_injected'] = all(word in text for word in ['postgres', 'typescript', 'rest', 'snake_case', '/v1', 'jwt'])
        checks['memory_supersede'] = 'memory_supersede' in tools(records[2])
        rows = records[2]['memories']
        old = [r for r in rows if 'jwt' in r['value'].lower() and r['status'] == 'superseded']
        checks['jwt_superseded_with_provenance'] = bool(old) and all(r['superseded_by'] and r['reason'] and r['source'] and r['created_at'] for r in old)
        checks['cookie_active'] = any('cookie' in r['value'].lower() and r['status'] == 'active' for r in rows)
        injected = records[3]['state']['memory_injected'].lower()
        checks['session_4_cookie_injected'] = 'cookie' in injected and 'jwt' not in injected
        checks['memory_history_read'] = 'memory_read' in tools(records[4])
    summary = {'created_at': datetime.now(timezone.utc).isoformat(),
               'status': 'passed' if len(records) == 5 and all(checks.values()) else 'failed',
               'steps': len(records), 'checks': checks,
               'note': 'Checks verify tool/events/store/injection. Review generated endpoint, middleware and historical answer separately.'}
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', default='http://127.0.0.1:8000')
    parser.add_argument('--out', type=Path, default=Path('reports/demo_output/memory-web'))
    parser.add_argument('--model', help='Override model; credentials remain on server')
    parser.add_argument('--tool-mode', choices=['native', 'prompt'])
    args = parser.parse_args()
    with httpx.Client(base_url=args.url, timeout=180) as client:
        result = collect(client, args.out, args.model, args.tool_mode)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
