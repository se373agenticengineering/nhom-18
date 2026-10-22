/* Browser regression for Person 5. Run on a fresh page via agent-browser eval --stdin.
 * All API responses below are fixtures; this does not implement/test memory persistence.
 */
(async () => {
  const originalFetch = window.fetch;
  let session = 0, ended = false, updated = false, failMemory = false, memoryReads = 0;
  const checks = [];
  const assert = (condition, label) => {
    if (!condition) throw new Error(label);
    checks.push(label);
  };
  const injected = () => session === 1 ? 'No saved conventions' : session === 2 ? 'auth.method = JWT' : 'auth.method = session cookie';
  const rows = () => [
    {id: 1, topic: 'auth', key: 'method', value: 'JWT', status: updated ? 'superseded' : 'active', superseded_by: updated ? 2 : null,
      reason: updated ? 'easy revoke' : null, source: 'agent', session_id: 'mock-1', created_at: '2026-10-22 10:00:00'},
    ...(updated ? [{id: 2, topic: 'auth', key: 'method', value: 'session cookie', status: 'active', source: 'agent', session_id: 'mock-2'}] : []),
  ];
  const json = (data, status = 200) => new Response(JSON.stringify(data), {status, headers: {'Content-Type': 'application/json'}});
  const waitIdle = async () => {
    for (let i = 0; i < 100 && state.busy; i++) await new Promise(resolve => setTimeout(resolve, 10));
    assert(!state.busy, 'request completed');
  };
  const create = async () => { $('config-form').requestSubmit(); await waitIdle(); };
  const chat = async (text) => { $('message').value = text; $('chat-form').requestSubmit(); await waitIdle(); };
  window.fetch = async (path, options = {}) => {
    if (path === '/api/sessions') { session++; ended = false; return json({session_id: `mock-${session}`}); }
    if (path === '/api/memory') { memoryReads++; return failMemory ? json({detail: 'Mock memory unavailable'}, 400) : json(rows()); }
    if (path.endsWith('/state')) return json({ended, context_limit: 32000, memory_injected: injected(), last_usage: {prompt_tokens: 50}});
    if (path.endsWith('/end')) {
      ended = true;
      return json({events: [{type: 'memory_extracted', data: {ops: [{op: 'add', topic: 'auth', key: 'method', value: 'session cookie'}]}}]});
    }
    if (path.endsWith('/chat')) {
      updated ||= JSON.parse(options.body).message === 'change auth';
      const name = updated ? 'memory_supersede' : 'memory_write';
      const events = [
        {type: 'memory_injected', data: {text: injected()}},
        {type: 'llm_response', data: {usage: {prompt_tokens: 50, completion_tokens: 5, estimated: true}}},
        {type: 'tool_call', data: {id: `call-${session}`, name, arguments: {value: updated ? 'session cookie' : 'JWT'}}},
        {type: 'tool_result', data: {id: `call-${session}`, name, result: updated ? 'superseded #1 -> #2' : 'saved #1'}},
        {type: 'final', data: {content: 'Mock answer <script>unsafe</script>'}},
      ];
      const bytes = new TextEncoder().encode(events.map(e => `data: ${JSON.stringify(e)}\r\n\r\n`).join(''));
      return new Response(new ReadableStream({start(controller) {
        // Split in the middle of frames to exercise ReadableStream/SSE buffering.
        for (let i = 0; i < bytes.length; i += 17) controller.enqueue(bytes.slice(i, i + 17));
        controller.close();
      }}), {headers: {'Content-Type': 'text/event-stream'}});
    }
    throw new Error(`Unexpected API: ${path}`);
  };
  try {
    document.querySelector('[name=memory]').checked = true;
    await create(); await chat('save conventions');
    assert($('tool-list').textContent.includes('memory_write'), 'memory tool streamed');
    assert($('messages').textContent.includes('<script>unsafe</script>') && !$('messages').querySelector('script'), 'model output rendered as text');
    await action('end');
    assert($('memory-extracted').textContent.includes('session cookie'), 'extraction shown on end');
    await create(); await chat('write endpoint');
    assert($('memory-injected').textContent === 'auth.method = JWT', 'new session injection shown');
    const readsBefore = memoryReads;
    await chat('change auth');
    assert(memoryReads > readsBefore, 'memory refreshed after chat');
    assert($('memory-rows').querySelectorAll('tr.superseded').length === 1, 'JWT row marked superseded');
    assert($('memory-rows').textContent.includes('easy revoke') && $('memory-rows').textContent.includes('#2'), 'replacement metadata shown');
    assert($('memory-injected').textContent.includes('JWT'), 'injected context remains distinct from updated store');
    await action('end'); await create(); await chat('middleware');
    assert($('memory-injected').textContent === 'auth.method = session cookie', 'next session cookie injection shown');
    failMemory = true; await refreshMemory();
    assert(!$('memory-rows').children.length && $('memory-status').textContent.includes('Mock memory unavailable'), 'error clears stale memory rows');
    failMemory = false; await refreshMemory();
    selectTab($('tab-memory'));
    notice('MOCK / FIXTURE — kiểm tra UI, không phải kết quả model hoặc plugin memory thật.');
    return {passed: checks.length, checks};
  } finally { window.fetch = originalFetch; }
})();
