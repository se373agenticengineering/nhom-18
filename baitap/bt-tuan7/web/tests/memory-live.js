/* Live UI evidence driver. No mocks; the running server supplies the provider.
 * Load on a fresh page, call demoMemoryStep(0)..(4) sequentially, inspect results
 * and save screenshots before the next step. Credentials never enter this file.
 */
window.demoRecords = [];
window.demoLastResult = null;
window.demoMemoryStep = async function(index) {
  const prompts = [
    'Dự án dùng PostgreSQL, TypeScript. API REST, JSON field snake_case, prefix /v1. Auth dùng JWT. Hãy lưu đủ các quy ước đã chốt vào memory.',
    'Viết endpoint lấy danh sách user, kèm schema bảng. Tuân thủ quy ước dự án đã lưu.',
    'Đổi auth sang session cookie để dễ revoke. Dùng memory_search tìm quy ước auth hiện hành rồi memory_supersede bản JWT, ghi lý do thay đổi.',
    'Viết middleware kiểm tra đăng nhập theo quy ước dự án hiện hành.',
    'Trước đây auth dùng gì, vì sao đổi? Đọc memory chi tiết của chủ đề auth để kiểm tra lịch sử.',
  ];
  if (index !== window.demoRecords.length) throw new Error('Run steps 0 through 4 in order');
  const idle = async () => {
    const start = Date.now();
    while (state.busy) {
      if (Date.now() - start > 600000) throw new Error('UI request timed out');
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  };
  const events = [];
  const originalHandler = eventReceived;
  eventReceived = event => { events.push(event); originalHandler(event); };
  try {
    if (index < 4) {
      document.querySelector('[name=memory]').checked = true;
      $('config-form').requestSubmit(); await idle();
      if (!state.id || state.ended) throw new Error($('notice').textContent || 'Session not created');
    }
    $('message').value = prompts[index];
    $('chat-form').requestSubmit(); await idle();
    const chatEvents = [...events];
    if (!chatEvents.some(e => e.type === 'final') || chatEvents.some(e => e.type === 'error')) {
      throw new Error($('notice').textContent || 'No final event');
    }
    const record = {step: index + 1, session_id: state.id, prompt: prompts[index], events: chatEvents,
      state: await (await request(`/api/sessions/${state.id}/state`)).json(),
      memories: await (await request('/api/memory')).json()};
    if ([0, 1, 2, 4].includes(index)) {
      events.length = 0; await action('end');
      if (!state.ended) throw new Error($('notice').textContent || 'Session not ended');
      record.end_events = [...events];
    }
    window.demoRecords.push(record);
    selectTab($('tab-memory'));
    $('memory').scrollTop = 0; window.scrollTo(0, 0);
    const result = {step: index + 1, session_id: state.id,
      tools: chatEvents.filter(e => e.type === 'tool_call').map(e => e.data.name),
      memory_count: record.memories.length,
      injected: record.state.memory_injected,
      usage: record.state.usage_total};
    window.demoLastResult = result;
    return result;
  } finally { eventReceived = originalHandler; }
};
window.showRecordedDemoStep = async function(index) {
  // Repaint recorded REAL events for readable screenshots, without calling the
  // model again or changing any database. The table still reads the live API.
  const record = window.demoRecords[index];
  if (!record) throw new Error('Step has not been recorded');
  state.id = record.session_id; state.busy = false; state.ended = Boolean(record.end_events);
  state.points = []; state.tools.clear(); state.response = null;
  $('messages').replaceChildren(); $('tool-list').replaceChildren();
  $('tool-count').textContent = '0'; $('tools-empty').hidden = false;
  message('user', record.prompt);
  for (const event of record.events) eventReceived(event);
  $('memory-injected').textContent = record.state.memory_injected;
  $('session-label').textContent = `Session ${record.session_id} · xem lại event thật`;
  controls('Xem lại dữ liệu demo thật');
  selectTab($('tab-memory')); await refreshMemory();
  $('memory').scrollTop = 0;
  $('memory-injected').scrollTop = $('memory-injected').scrollHeight;
  window.scrollTo(0, 0);
};
'Live UI driver ready';
