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

import json
import logging
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr
from starlette.concurrency import iterate_in_threadpool
from agent.config import AgentConfig
from agent.factory import Features, build_agent, find_plugin

app = FastAPI(title="bt-tuan7 agent")
STATIC = Path(__file__).parent / "static"


class FeatureInput(BaseModel):
    memory: bool = False
    compaction: bool = False
    codemode: bool = False
    native_log_tools: bool = False


class SessionInput(BaseModel):
    base_url: str | None = None
    api_key: SecretStr | None = None
    model: str | None = None
    tool_mode: Literal["native", "prompt"] | None = None
    context_limit: int | None = Field(default=None, ge=128, le=10_000_000)
    features: FeatureInput = Field(default_factory=FeatureInput)


class ChatInput(BaseModel):
    message: str = Field(min_length=1, max_length=1_000_000)


@dataclass
class Session:
    agent: object
    lock: threading.Lock = field(default_factory=threading.Lock)
    ended: bool = False
    memory_injected: str = ""
    compactions: list = field(default_factory=list)
    checkpoint: object = None


SESSIONS: dict[str, Session] = {}


def install_log_redaction():
    """Sanitize plugin/SDK logs too, including formatted exception tracebacks.

    A record factory runs before handlers (including Uvicorn and test capture),
    so a plugin's logger.exception cannot expose a Web session credential.
    """
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_web_redaction", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        keys = [s.agent.config.api_key for s in list(SESSIONS.values()) if s.agent.config.api_key]
        if not keys:
            return record

        def redact(text):
            for key in sorted(keys, key=len, reverse=True):
                for variant in (key, repr(key)[1:-1], json.dumps(key)[1:-1]):
                    text = text.replace(variant, "[REDACTED]")
            return text

        def redact_args(value):
            if isinstance(value, str):
                return redact(value)
            if isinstance(value, tuple):
                return tuple(redact_args(item) for item in value)
            if isinstance(value, list):
                return [redact_args(item) for item in value]
            if isinstance(value, dict):
                return {name: redact_args(item) for name, item in value.items()}
            return value

        # Uvicorn's AccessFormatter unpacks the five positional arguments;
        # preserve structured logging and numeric types instead of flattening.
        message = str(record.msg)
        if record.args:
            parts = re.split(r"(%(?:\([^)]+\))?[-+#0 ]*\d*(?:\.\d+)?[diouxXeEfFgGcrsa%])", message)
            record.msg = "".join(part if i % 2 else redact(part) for i, part in enumerate(parts))
        else:
            record.msg = redact(message)
        record.args = redact_args(record.args)
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return record

    factory._web_redaction = True
    logging.setLogRecordFactory(factory)


install_log_redaction()


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Default validation errors echo raw input, possibly including credentials.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()
    ]})


def safe(value, key=""):
    value = json.loads(json.dumps(value, ensure_ascii=False,
                       default=lambda obj: asdict(obj) if is_dataclass(obj) else str(obj)))

    def redact(item, free_form=False):
        if isinstance(item, str):
            return item.replace(key, "[REDACTED]") if key else item
        if isinstance(item, list):
            return [redact(child, free_form) for child in item]
        if isinstance(item, dict):
            # Only user/model-defined property names may be changed. Event,
            # history and usage fields must remain valid even for keys such as
            # "content" or "prompt_tokens" used by local providers.
            return {(redact(name) if free_form else name):
                    redact(child, free_form or name in ("arguments", "result"))
                    for name, child in item.items()}
        return item

    return redact(value)


def get_session(session_id):
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session không tồn tại")
    return SESSIONS[session_id]


def acquire(session):
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "Session đang xử lý request khác")
    if session.ended:
        session.lock.release()
        raise HTTPException(400, "Session đã kết thúc; hãy tạo session mới")


def record(session, event):
    if event.type == "memory_injected":
        session.memory_injected = event.data.get("text", "")
    elif event.type == "compacted":
        session.compactions.append(event.data)
        session.checkpoint = event.data.get("checkpoint")
    return {"type": event.type, "data": safe(event.data, session.agent.config.api_key)}


@app.post("/api/sessions")
def create_session(body: SessionInput):
    if body.features.codemode and body.features.native_log_tools:
        raise HTTPException(400, "Chọn codemode hoặc native_log_tools để so sánh benchmark")
    try:
        config = AgentConfig.from_env().with_(
            base_url=body.base_url, api_key=body.api_key.get_secret_value() if body.api_key else None,
            model=body.model, tool_mode=body.tool_mode, context_limit=body.context_limit)
        # The new core defaults to persistent transcripts when loaded from env.
        # Web sessions are RAM-only, including user/model text that may echo keys.
        config = replace(config, log_dir="")
        session_id = uuid.uuid4().hex
        agent = build_agent(config, Features(**body.features.model_dump()), session_id=session_id)
        if config.tool_mode == "prompt" and urlparse(config.base_url).hostname == "generativelanguage.googleapis.com":
            from web.provider import GeminiWebClient
            agent.client = GeminiWebClient(config)
        if config.tool_mode == "prompt" and body.features.memory:
            # Reinforce the existing core protocol for providers which flatten
            # JSON arguments. This changes no tool or memory implementation.
            agent.history[0]["content"] += (
                '\n\nTool protocol: Every tool call MUST use a fenced ```tool JSON object '
                'with exactly "name" and "arguments". Put ALL function parameters inside '
                'the "arguments" object, never beside "name". Example: '
                '{"name":"memory_search","arguments":{"query":"auth"}}. '
                'Follow project conventions already present in the system context. '
                'If a tool fails, retain these conventions; do not replace them with defaults '
                'or ask the user to repeat information already provided in the context.'
            )
    except Exception as exc:
        selected = ", ".join(k for k, v in body.features.model_dump().items() if v) or "core"
        raise HTTPException(400, f"Không tạo được session ({selected}): {type(exc).__name__}. Kiểm tra cấu hình và plugin đã được triển khai.") from None
    SESSIONS[session_id] = Session(agent)
    return {"session_id": session_id}


@app.post("/api/sessions/{session_id}/chat")
async def chat(session_id: str, body: ChatInput):
    if not body.message.strip():
        raise HTTPException(422, "Tin nhắn không được trống")
    session = get_session(session_id)
    acquire(session)

    def events():
        try:
            for event in session.agent.run_iter(body.message):
                yield "data: " + json.dumps(record(session, event), ensure_ascii=False, default=str) + "\n\n"
        except Exception:
            # A hook may fail after an assistant tool_call was appended, before
            # its result. Such a history cannot safely be reused by the provider.
            session.ended = True
            yield 'data: {"type":"error","data":{"message":"Không chạy được agent; kiểm tra provider và plugin."}}\n\n'

    async def stream():
        completed = False
        source = events()
        try:
            async for frame in iterate_in_threadpool(source):
                yield frame
            completed = True
        finally:
            # Core updates history after some yields. A disconnected stream may
            # leave unmatched native tool calls; never reuse that transcript.
            if not completed:
                session.ended = True
            source.close()
            session.lock.release()
    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/sessions/{session_id}/state")
def state(session_id: str):
    session = get_session(session_id)
    if not session.lock.acquire(blocking=False):
        raise HTTPException(409, "Session đang xử lý request khác")
    try:
        agent = session.agent
        return safe({"history": agent.history, "usage_total": agent.usage_total,
                     "last_usage": agent.last_usage, "context_limit": agent.config.context_limit,
                     "memory_injected": session.memory_injected or agent.state.get("memory_injected", ""),
                     "compactions": session.compactions or agent.state.get("compactions", []),
                     "checkpoint": session.checkpoint or agent.state.get("checkpoint"), "ended": session.ended},
                    agent.config.api_key)
    finally:
        session.lock.release()


@app.post("/api/sessions/{session_id}/compact")
def compact(session_id: str):
    session = get_session(session_id)
    acquire(session)
    try:
        plugin = find_plugin(session.agent, "CompactionPlugin")
        if plugin is None:
            raise HTTPException(400, "Session chưa bật compaction")
        try:
            report = plugin.compact_now(session.agent)
            events = [record(session, ev) for ev in session.agent._drain()]
            return {"report": safe(report, session.agent.config.api_key), "events": events}
        except Exception:
            raise HTTPException(400, "Compaction chưa sẵn sàng hoặc provider bị lỗi") from None
    finally:
        session.lock.release()


@app.post("/api/sessions/{session_id}/end")
def end(session_id: str):
    session = get_session(session_id)
    acquire(session)
    try:
        try:
            events = [record(session, ev) for ev in session.agent.end_session()]
        except Exception:
            raise HTTPException(400, "Không kết thúc được session; kiểm tra plugin/provider rồi thử lại") from None
        session.ended = True
        return {"events": events}
    finally:
        session.lock.release()


@app.get("/api/memory")
def memory():
    try:
        from memory.store import MemoryStore
        store = MemoryStore("data/memory.db")
        # The merged store intentionally returns [] for an empty search query.
        # Enumerate topics, then retrieve full version history via public APIs.
        rows = []
        for topic in store.topics():
            items = store.search(topic, include_superseded=True)
            rows.extend(item for item in items if item.topic == topic)
        for session in list(SESSIONS.values()):
            rows = safe(rows, session.agent.config.api_key)
        return safe(rows)
    except (ImportError, NotImplementedError):
        raise HTTPException(400, "MemoryStore chưa được triển khai (chờ Người 2)") from None
    except Exception:
        raise HTTPException(400, "Không đọc được memory store") from None


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="static")
