"""Web UI backend. Chạy: uvicorn web.app:app --reload   (spec: docs/tasks/UI-demo-baocao.md)

API:
  POST /api/sessions                      body {base_url, api_key, model, tool_mode, features{...}} -> {session_id}
  POST /api/sessions/{id}/chat            body {message} -> text/event-stream, mỗi Event 1 dòng `data: {json}`
  POST /api/sessions/{id}/compact         -> CompactReport (lỗi 400 nếu chưa bật compaction)
  POST /api/sessions/{id}/end             -> gọi agent.end_session() (chạy extractor)
  GET  /api/sessions/{id}/state           -> {history, usage_total, last_usage, memory_injected, compactions}
  GET  /api/memory                        -> danh sách memory (active + superseded)
  GET  /                                  -> web/static/index.html

API key chỉ giữ trong RAM của server, KHÔNG trả lại cho client, KHÔNG ghi log.
"""
from __future__ import annotations

from fastapi import FastAPI

app = FastAPI(title="bt-tuan7 agent")

# TODO(người 5): SESSIONS: dict[str, Agent]; dùng agent.factory.build_agent + Features.
# run_iter là generator đồng bộ -> chạy trong threadpool (starlette.concurrency.iterate_in_threadpool).
