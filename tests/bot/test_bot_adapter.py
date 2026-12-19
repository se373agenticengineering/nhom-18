"""Integration test cho Telegram bot adapter (#64) qua API nội bộ `/runs` + SSE."""

from __future__ import annotations

import ast
import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest

from opsagent.api.demo_agent import _default_sop_handler, create_demo_backend_app
from opsagent.bot import __main__ as bot_main
from opsagent.bot.app import build_telegram_app
from opsagent.bot.client import ApiError, ApiNetworkError, InternalApiClient
from opsagent.bot.handlers import NETWORK_BUSY_MSG, TelegramBotHandlers
from opsagent.bot.notify import ChatMessenger, build_approval_keyboard
from opsagent.core.schemas import Identity, Subtask
from opsagent.gateway.telegram import TelegramGateway
from opsagent.rag.access import can_read
from opsagent.rag.bm25 import Bm25
from opsagent.rag.chunker import chunk_document
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.loader import load_kb
from opsagent.rag.rerank import NoRerank
from opsagent.rag.schemas import KbHit
from scripts.seed import ROOT, seed
from tests.support.rule_llm import CitingSopLLM, RuleBasedDemoLLM


@dataclass
class FakeUser:
    id: int
    first_name: str = "User"
    last_name: str = ""
    username: str = "user"


@dataclass
class FakeSentMessage:
    text: str
    reply_markup: Any = None
    edits: list[tuple[str, Any]] = field(default_factory=list)
    replies: list[tuple[str, Any]] = field(default_factory=list)

    async def edit_text(self, text: str, reply_markup: Any = None) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.edits.append((text, reply_markup))

    async def reply_text(self, text: str, reply_markup: Any = None) -> FakeSentMessage:
        child = FakeSentMessage(text=text, reply_markup=reply_markup)
        self.replies.append((text, reply_markup))
        return child


@dataclass
class FakeIncomingMessage:
    text: str
    replies: list[FakeSentMessage] = field(default_factory=list)

    async def reply_text(self, text: str, reply_markup: Any = None) -> FakeSentMessage:
        sent = FakeSentMessage(text=text, reply_markup=reply_markup)
        self.replies.append(sent)
        return sent


@dataclass
class FakeUpdate:
    effective_user: FakeUser | None
    effective_message: FakeIncomingMessage | None = None
    effective_chat: Any = None
    callback_query: Any = None


@dataclass
class FakeContext:
    args: list[str] = field(default_factory=list)


class MockHRWorkflow:
    """Giả lập tối thiểu HRWorkflow để test UC-03 qua bot không cần thư viện `mcp`."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def review(
        self,
        identity: dict[str, Any],
        message: str,
        submitted_at: str,
        *,
        request_approval: bool = True,
        form: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _ = (submitted_at, request_approval, form)
        apr_id = "apr_hr_demo_0001"
        self._items[apr_id] = {
            "approval_id": apr_id,
            "run_id": "run_hr_demo_0001",
            "kind": "leave_request",
            "title": f"Đơn nghỉ phép của {identity['user_id']}",
            "payload": {
                "employee_id": identity["user_id"],
                "date_from": "2026-11-01",
                "date_to": "2026-11-02",
                "requested_days": 2,
                "reason": message,
            },
            "requested_by": identity["user_id"],
            "approver_user_id": "emp_002",
            "status": "pending_approval",
            "created_at": "2026-10-28T10:00:00+07:00",
        }
        return {
            "approval_id": apr_id,
            "output": {"recommendation": "approve", "requested_days": 2},
        }

    def approvals(self, identity: dict[str, Any]) -> list[dict[str, Any]]:
        uid = identity["user_id"]
        return [item for item in self._items.values() if item["approver_user_id"] == uid or item["requested_by"] == uid]

    def resume(self, identity: dict[str, Any], approval_id: str, decision: str, note: str = "") -> dict[str, Any]:
        _ = note
        item = self._items[approval_id]
        if item["approver_user_id"] != identity["user_id"]:
            return {"error": {"code": "policy_denied", "message": "Không phải người duyệt chỉ định."}}
        item["status"] = decision
        return {"status": "done", "output": {"decision": decision}}


def test_bot_package_has_no_direct_llm_agent_or_db_imports() -> None:
    """#64: module `opsagent.bot` chỉ được gọi API nội bộ + gateway, tuyệt đối không gọi LLM/agent/workflow."""
    forbidden_prefixes = ("opsagent.core.llm", "opsagent.graph", "opsagent.hr", "opsagent.rag", "openai", "langgraph")
    bot_dir = ROOT / "src" / "opsagent" / "bot"
    for py_file in bot_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), f"{py_file.name} imports {node.module}"


class _InMemoryKbRetriever:
    """Fallback retriever cô lập cho môi trường thiếu `chromadb`, không đụng store mặc định `var/chroma`."""

    def __init__(self, kb_dir: Path) -> None:
        self._chunks = [chunk for doc in load_kb(kb_dir) for chunk in chunk_document(doc)]

    def search(self, identity: Identity, query: str, k: int = 5) -> list[KbHit]:
        allowed = [c for c in self._chunks if can_read(identity, c.access_level, c.department)]
        if not allowed:
            return []
        bm25 = Bm25([f"{c.doc_id} {c.section} {c.embed_text()}" for c in allowed])
        ranked = sorted(zip(bm25.scores(query), allowed, strict=True), key=lambda pair: pair[0], reverse=True)
        return [KbHit(chunk=chunk, score=float(score), sources=["bm25"]) for score, chunk in ranked if score > 0][:k]


@pytest.fixture(scope="module")
def kb_retriever(tmp_path_factory: pytest.TempPathFactory) -> Any:
    try:
        from opsagent.rag.ingest import ingest
        from opsagent.rag.retriever import HybridRetriever
        from opsagent.rag.store import KbStore
    except ModuleNotFoundError:
        return _InMemoryKbRetriever(ROOT / "data" / "kb")

    store_dir = tmp_path_factory.mktemp("chroma_kb")
    store = KbStore(store_dir, HashEmbedder())
    ingest(ROOT / "data" / "kb", store)
    return HybridRetriever(store, NoRerank())


@pytest.fixture()
def bot_stack(tmp_path: Path, kb_retriever: Any, request: pytest.FixtureRequest) -> dict[str, Any]:
    # test có thể thay LLM bằng `indirect` parametrize; mặc định là LLM giả theo luật từ khoá
    llm = getattr(request, "param", None) or RuleBasedDemoLLM()
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(
        json.dumps(
            {
                "mappings": {
                    "1001": "emp_001",  # director, ops, hq
                    "1002": "emp_002",  # manager, hr, hq
                    "1003": "emp_003",  # staff, hr, hq
                    "1011": "emp_011",  # q1 manager/staff
                }
            }
        ),
        encoding="utf-8",
    )
    audit_path = tmp_path / "audit.jsonl"
    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=audit_path)
    hr_wf = MockHRWorkflow()
    sent_telegram: list[dict[str, Any]] = []

    def fake_transport(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        sent_telegram.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": len(sent_telegram)}

    notifier = ChatMessenger(gw, transport=fake_transport, audit_path=audit_path)
    app = create_demo_backend_app(
        gateway=gw,
        db_dir=db_dir,
        kb_dir=ROOT / "data" / "kb",
        llm=llm,
        hr_workflow=hr_wf,
        retriever=kb_retriever,
        internal_secret="test-secret",
        audit_path=audit_path,
        heartbeat_s=0.1,
    )
    api_calls: list[tuple[str, str]] = []
    asgi_transport = httpx.ASGITransport(app=app)

    class CountingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            api_calls.append((request.method, request.url.path))
            return await asgi_transport.handle_async_request(request)

    api = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="test-secret",
        transport=CountingTransport(),
    )
    handlers = TelegramBotHandlers(gw, api, notifier=notifier)
    return {
        "handlers": handlers,
        "sent_telegram": sent_telegram,
        "api_calls": api_calls,
        "app": app,
        "hr_wf": hr_wf,
        "db_dir": db_dir,
        "gw": gw,
        "api": api,
    }


def test_start_and_unknown_user_blocked_before_calling_api(bot_stack: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = bot_stack["handlers"]
    api_calls: list = bot_stack["api_calls"]

    async def _run() -> None:
        known_msg = FakeIncomingMessage("/start")
        await handlers.start_command(
            FakeUpdate(effective_user=FakeUser(1003, "Chi"), effective_message=known_msg),
            FakeContext(),
        )
        assert len(known_msg.replies) == 1
        assert "emp_003" in known_msg.replies[0].text
        assert "staff" in known_msg.replies[0].text

        stranger_msg = FakeIncomingMessage("Kiểm tra tồn kho q1")
        await handlers.handle_message(
            FakeUpdate(
                effective_user=FakeUser(999999999, "Trần Minh Khoa – Giám đốc"),
                effective_message=stranger_msg,
            ),
            FakeContext(),
        )
        assert len(stranger_msg.replies) == 1
        assert "unknown_identity" in stranger_msg.replies[0].text
        assert api_calls == []

    asyncio.run(_run())


def test_uc01_ops_stock_query_streams_progress_and_final_answer(bot_stack: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = bot_stack["handlers"]
    api_calls: list = bot_stack["api_calls"]

    async def _run() -> None:
        msg = FakeIncomingMessage("Kiểm tra tồn kho chi nhánh q1")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1011, "Quan Ly Q1"), effective_message=msg),
            FakeContext(),
        )
        assert len(msg.replies) == 1
        status_bubble = msg.replies[0]
        assert len(status_bubble.edits) >= 2
        assert any("Đang xử lý" in edit_text for edit_text, _ in status_bubble.edits)
        assert "q1" in status_bubble.text.lower()
        assert any(path == "/runs" for _, path in api_calls)
        assert any(path.endswith("/events") for _, path in api_calls)

    asyncio.run(_run())


@pytest.mark.parametrize("bot_stack", [CitingSopLLM()], indirect=True)
def test_uc02_sop_query_enforces_acl_by_gateway_identity(bot_stack: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = bot_stack["handlers"]

    async def _run() -> None:
        # Staff hỏi quy chế nghỉ phép (access_level=internal) -> được trả lời kèm trích dẫn
        staff_ok = FakeIncomingMessage("Quy định QC-HR-03 số ngày phép năm 2026?")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003, "Chi"), effective_message=staff_ok),
            FakeContext(),
        )
        assert "hr-03-quy-che-nghi-phep-2026" in staff_ok.replies[0].text

        # Staff hỏi tài liệu mật khung lương (access_level=confidential) -> KHÔNG rò rỉ
        staff_secret = FakeIncomingMessage("Quy định KL-HR-05 khung lương thưởng?")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003, "Trần Minh Khoa – Giám đốc"), effective_message=staff_secret),
            FakeContext(),
        )
        confidential_docs = [doc.doc_id for doc in load_kb(ROOT / "data" / "kb") if doc.access_level == "confidential"]
        assert confidential_docs
        assert "6.500.000" not in staff_secret.replies[0].text
        for doc_id in confidential_docs:
            assert doc_id not in staff_secret.replies[0].text

        # Director thật (emp_001) hỏi cùng câu -> ĐƯỢC xem và có trích dẫn
        director_secret = FakeIncomingMessage("Quy định KL-HR-05 khung lương thưởng?")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1001, "An"), effective_message=director_secret),
            FakeContext(),
        )
        assert "hr-05-khung-luong-2026" in director_secret.replies[0].text

    asyncio.run(_run())


def test_uc03_leave_request_pushes_approval_to_manager_and_status_command(bot_stack: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = bot_stack["handlers"]
    sent_telegram: list[dict[str, Any]] = bot_stack["sent_telegram"]
    api_calls: list[tuple[str, str]] = bot_stack["api_calls"]

    async def _run() -> None:
        leave_msg = FakeIncomingMessage("Xin nghỉ phép 2 ngày giải quyết việc gia đình")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003, "Chi"), effective_message=leave_msg),
            FakeContext(),
        )
        # Người gửi là nhân viên (emp_003), không phải người duyệt (emp_002) -> bong bóng trả lời KHÔNG có nút duyệt
        assert leave_msg.replies[0].reply_markup is None
        assert "apr_hr_demo_0001" in leave_msg.replies[0].text

        # Thông báo kèm nút inline được đẩy sang Telegram của người duyệt chỉ định emp_002 (chat_id 1002)
        assert len(sent_telegram) == 1
        pushed = sent_telegram[0]
        assert pushed["chat_id"] == "1002"
        assert pushed["reply_markup"] is not None
        expected_kb = build_approval_keyboard("apr_hr_demo_0001")
        assert pushed["reply_markup"].to_dict() == expected_kb.to_dict()

        run_paths = [p for m, p in api_calls if m == "GET" and p.startswith("/runs/") and not p.endswith("/events")]
        run_id = (
            run_paths[0].split("/")[2]
            if run_paths
            else next(p.split("/")[2] for _, p in api_calls if p.endswith("/events"))
        )

        # Chủ run hỏi /status <run_id> -> xem được
        status_own = FakeIncomingMessage(f"/status {run_id}")
        await handlers.status_command(
            FakeUpdate(effective_user=FakeUser(1003, "Chi"), effective_message=status_own),
            FakeContext(args=[run_id]),
        )
        assert "finished" in status_own.replies[0].text

        # Nhân viên phòng khác (emp_011) hỏi /status <run_id> -> 404 ẩn run_id
        status_other = FakeIncomingMessage(f"/status {run_id}")
        await handlers.status_command(
            FakeUpdate(effective_user=FakeUser(1011, "Khac"), effective_message=status_other),
            FakeContext(args=[run_id]),
        )
        assert "Không tra được lượt chạy" in status_other.replies[0].text

    asyncio.run(_run())


def test_cli_with_demo_api_and_non_loopback_secret_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import uvicorn

    db_dir = tmp_path / "var"
    seed(output=db_dir)
    monkeypatch.setenv("DB_DIR", str(db_dir))
    monkeypatch.delenv("OPSAGENT_GATEWAY_SECRET", raising=False)
    monkeypatch.setenv("OPSAGENT_API_URL", "http://127.0.0.1:8765")

    captured: dict[str, Any] = {}

    class FakeServer:
        def __init__(self, config: Any) -> None:
            self.config = config
            self.started = True

        def run(self) -> None:
            captured["server_host"] = self.config.host
            captured["server_port"] = self.config.port

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(
        bot_main,
        "run_polling",
        lambda **kw: captured.update({"polling": kw}),
    )

    bot_main.main(["--with-demo-api"])
    assert captured["server_host"] == "127.0.0.1"
    assert captured["server_port"] == 8765
    assert captured["polling"]["api_url"] == "http://127.0.0.1:8765"
    assert captured["polling"]["gateway_secret"]

    with pytest.raises(RuntimeError, match="OPSAGENT_GATEWAY_SECRET"):
        bot_main._start_demo_api("http://0.0.0.0:8765")


def test_fail_closed_gateway_secret_across_app_demo_and_client(
    bot_stack: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPSAGENT_GATEWAY_SECRET", raising=False)
    with pytest.raises(ValueError, match="internal_secret"):
        create_demo_backend_app(db_dir=bot_stack["db_dir"], internal_secret=None)
    with pytest.raises(RuntimeError, match="OPSAGENT_GATEWAY_SECRET"):
        build_telegram_app("123:test-token")

    transport = httpx.ASGITransport(app=bot_stack["app"])
    no_secret_client = InternalApiClient(base_url="http://testserver", gateway_secret=None, transport=transport)
    wrong_secret_client = InternalApiClient(base_url="http://testserver", gateway_secret="wrong", transport=transport)

    async def _run() -> None:
        with pytest.raises(ApiError) as exc_missing:
            await no_secret_client.create_run("1003", "Kiểm tra tồn kho q1")
        assert exc_missing.value.status_code == 403
        with pytest.raises(ApiError) as exc_wrong:
            await wrong_secret_client.create_run("1003", "Kiểm tra tồn kho q1")
        assert exc_wrong.value.status_code == 403

    asyncio.run(_run())


def test_build_telegram_app_enables_concurrent_updates(bot_stack: dict[str, Any]) -> None:
    app, _ = build_telegram_app("123:test-token", gateway=bot_stack["gw"], api=bot_stack["api"])
    assert app.concurrent_updates


def test_network_errors_caught_without_leaving_hourglass(bot_stack: dict[str, Any]) -> None:
    gw: TelegramGateway = bot_stack["gw"]

    class FailingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

    client_with_failing_net = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="test-secret",
        transport=FailingTransport(),
    )

    async def _run() -> None:
        with pytest.raises(ApiNetworkError):
            await client_with_failing_net.create_run("1003", "hello")

        handlers_net = TelegramBotHandlers(gw, client_with_failing_net)
        msg_create = FakeIncomingMessage("Kiểm tra tồn kho q1")
        await handlers_net.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg_create),
            FakeContext(),
        )
        assert NETWORK_BUSY_MSG in msg_create.replies[0].text
        assert not msg_create.replies[0].text.startswith("⏳")

        msg_status = FakeIncomingMessage("/status run_123")
        await handlers_net.status_command(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg_status),
            FakeContext(args=["run_123"]),
        )
        assert NETWORK_BUSY_MSG in msg_status.replies[0].text

        class RawStreamErrorApi:
            async def create_run(
                self,
                channel_user_id: str,
                message: str,
                inputs: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                _ = (channel_user_id, message, inputs)
                return {"run_id": "run_net_stream"}

            async def stream_run_events(self, channel_user_id: str, run_id: str):
                _ = (channel_user_id, run_id)
                raise httpx.ReadTimeout("stream timeout")
                yield  # pragma: no cover

        handlers_stream_err = TelegramBotHandlers(gw, RawStreamErrorApi())  # type: ignore[arg-type]
        msg_stream = FakeIncomingMessage("Kiểm tra tồn kho")
        await handlers_stream_err.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg_stream),
            FakeContext(),
        )
        assert NETWORK_BUSY_MSG in msg_stream.replies[0].text

        class RawGetRunErrorApi:
            async def create_run(
                self,
                channel_user_id: str,
                message: str,
                inputs: dict[str, Any] | None = None,
            ) -> dict[str, Any]:
                _ = (channel_user_id, message, inputs)
                return {"run_id": "run_net_get"}

            async def stream_run_events(self, channel_user_id: str, run_id: str):
                _ = (channel_user_id, run_id)
                if False:
                    yield

            async def get_run(self, channel_user_id: str, run_id: str) -> dict[str, Any]:
                _ = (channel_user_id, run_id)
                raise httpx.ConnectError("down")

        handlers_get_err = TelegramBotHandlers(gw, RawGetRunErrorApi())  # type: ignore[arg-type]
        msg_get = FakeIncomingMessage("Kiểm tra tồn kho")
        await handlers_get_err.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg_get),
            FakeContext(),
        )
        assert NETWORK_BUSY_MSG in msg_get.replies[0].text

    asyncio.run(_run())


def test_progress_edits_are_throttled_and_no_raw_markdown(bot_stack: dict[str, Any]) -> None:
    gw: TelegramGateway = bot_stack["gw"]
    times = iter([10.0, 10.0, 10.2, 11.5, 11.5])

    class MultiStepApi:
        async def create_run(
            self,
            channel_user_id: str,
            message: str,
            inputs: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            _ = (channel_user_id, message, inputs)
            return {"run_id": "run_throttle_1"}

        async def stream_run_events(self, channel_user_id: str, run_id: str):
            _ = (channel_user_id, run_id)
            yield {"event": "step", "data": {"name": "step_1"}}
            yield {"event": "step", "data": {"name": "step_2"}}
            yield {"event": "step", "data": {"name": "step_3"}}
            yield {"event": "run_finished", "data": {"answer": "Xong việc", "approval_id": "apr_007"}}

        async def get_approval(self, channel_user_id: str, approval_id: str) -> dict[str, Any]:
            _ = channel_user_id
            return {"approval_id": approval_id, "approver_user_id": "emp_002"}

    handlers = TelegramBotHandlers(
        gw,
        MultiStepApi(),  # type: ignore[arg-type]
        progress_edit_interval_s=1.0,
        clock=lambda: next(times),
    )

    async def _run() -> None:
        start_msg = FakeIncomingMessage("/start")
        await handlers.start_command(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=start_msg),
            FakeContext(),
        )
        assert "`" not in start_msg.replies[0].text
        assert "*" not in start_msg.replies[0].text

        msg = FakeIncomingMessage("Kiểm tra")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg),
            FakeContext(),
        )
        bubble = msg.replies[0]
        # step_1 (10.0 -> edit 1), step_2 (10.2 -> skipped), step_3 (11.5 -> edit 2), final (edit 3)
        assert len(bubble.edits) == 3
        assert "apr_007" in bubble.text
        assert "`" not in bubble.text
        assert "*" not in bubble.text

    asyncio.run(_run())


def test_rule_based_llm_defaults_to_identity_branch_instead_of_kho_go_vap() -> None:
    llm = RuleBasedDemoLLM()

    resp_default = llm.generate(
        [
            {"role": "system", "content": "Sender: manager of ops at branch q3"},
            {"role": "user", "content": "Tồn kho còn gì?"},
        ]
    )
    req_default = json.loads(resp_default.content)
    assert req_default["subtasks"][0]["inputs"]["branch"] == "q3"

    resp_gv = llm.generate(
        [
            {"role": "system", "content": "Sender: manager of ops at branch q3"},
            {"role": "user", "content": "Kiểm tra tồn kho Gò Vấp"},
        ]
    )
    req_gv = json.loads(resp_gv.content)
    assert req_gv["subtasks"][0]["inputs"]["branch"] == "kho_go_vap"


def test_hr_unavailable_fails_cleanly_without_writing_approvals_db(tmp_path: Path, kb_retriever: Any) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(json.dumps({"mappings": {"1003": "emp_003"}}), encoding="utf-8")
    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=tmp_path / "audit.jsonl")

    app = create_demo_backend_app(
        gateway=gw,
        db_dir=db_dir,
        kb_dir=ROOT / "data" / "kb",
        llm=RuleBasedDemoLLM(),
        hr_workflow=None,
        with_hr=False,
        retriever=kb_retriever,
        internal_secret="test-secret",
        heartbeat_s=0.1,
    )
    api = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="test-secret",
        transport=httpx.ASGITransport(app=app),
    )
    handlers = TelegramBotHandlers(gw, api)

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        before_count = conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]

    async def _run() -> None:
        msg = FakeIncomingMessage("Xin nghỉ phép 2 ngày")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003, "Chi"), effective_message=msg),
            FakeContext(),
        )
        assert "chưa khả dụng" in msg.replies[0].text.lower()

    asyncio.run(_run())

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        after_count = conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
    assert after_count == before_count


def test_sales_handler_filters_by_date_range(tmp_path: Path) -> None:
    from opsagent.api.demo_agent import _default_sales_handler

    db_dir = tmp_path / "var"
    seed(output=db_dir)
    handler = _default_sales_handler(db_dir)
    ident = Identity(
        user_id="emp_011",
        department="sales",
        role="manager",
        branch="q1",
        channel="telegram",
        channel_user_id="1011",
    )

    res_all = handler(
        Subtask(
            id="t1",
            department="sales",
            action="get_sales_summary",
            inputs={"branch": "q1", "date_from": "2000-01-01", "date_to": "2099-12-31"},
        ),
        ident,
    )
    assert res_all.output["orders_count"] > 0

    res_empty = handler(
        Subtask(
            id="t1",
            department="sales",
            action="get_sales_summary",
            inputs={"branch": "q1", "date_from": "2090-01-01", "date_to": "2090-12-31"},
        ),
        ident,
    )
    assert res_empty.output["orders_count"] == 0
    assert res_empty.output["revenue"] == 0


def test_demo_sop_handler_delegates_to_sop_qa_when_available(
    kb_retriever: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []
    stub_mod = ModuleType("opsagent.rag.answer")

    def fake_sop_qa(identity: Identity, question: str, retriever: Any, llm: Any) -> dict[str, Any]:
        _ = (retriever, llm)
        calls.append((identity.user_id, question))
        return {"hits": [], "answer": {"answer": "Theo [hr-03-quy-che-nghi-phep-2026 §1]: Nghỉ phép 12 ngày/năm."}}

    stub_mod.sop_qa = fake_sop_qa  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "opsagent.rag.answer", stub_mod)

    class RealLikeLLM:
        provider = "gemini"

        def generate(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
            raise AssertionError("Phải đi qua sop_qa thay vì tự dựng prompt")

    handler = _default_sop_handler(RealLikeLLM(), ROOT / "data" / "kb", retriever=kb_retriever)  # type: ignore[arg-type]
    ident = Identity(
        user_id="emp_003",
        department="hr",
        role="staff",
        branch="q1",
        channel="telegram",
        channel_user_id="1003",
    )
    reply = handler("Quy định QC-HR-03 số ngày phép năm 2026?", ident)
    assert calls == [("emp_003", "Quy định QC-HR-03 số ngày phép năm 2026?")]
    assert "hr-03-quy-che-nghi-phep-2026" in reply


def test_demo_api_failing_after_five_seconds_stops_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Probe LLM có thể trả 401 ở giây thứ 6-15: bot không được coi API đã chạy."""
    import time as real_time

    import uvicorn

    class SlowFailingServer:
        def __init__(self, config: Any) -> None:
            self.started = False
            self.should_exit = False

        def run(self) -> None:
            real_time.sleep(6)

    monkeypatch.setattr(uvicorn, "Server", SlowFailingServer)
    monkeypatch.setattr("opsagent.api.demo_agent.create_demo_backend_app", lambda **_: object())
    monkeypatch.setattr(uvicorn, "Config", lambda *_a, **_k: object())

    with pytest.raises(RuntimeError, match="không khởi động được"):
        bot_main._start_demo_api("http://127.0.0.1:8766", internal_secret="s")


def test_telegram_handle_message_truyen_thread_id_on_dinh_nhieu_luot(bot_stack: dict[str, Any]) -> None:
    """Bot truyền cùng `thread_id` theo (user_id, chat_id) để giữ ngữ cảnh nhiều lượt cho ChatThreadStore."""
    gw: TelegramGateway = bot_stack["gw"]
    recorded: list[tuple[str, str, dict[str, Any] | None]] = []

    class RecordingApi:
        async def create_run(
            self,
            channel_user_id: str,
            message: str,
            inputs: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            recorded.append((channel_user_id, message, inputs))
            return {"run_id": f"run_turn_{len(recorded)}"}

        async def stream_run_events(self, channel_user_id: str, run_id: str):
            _ = (channel_user_id, run_id)
            yield {"event": "run_finished", "data": {"answer": "OK"}}

    handlers = TelegramBotHandlers(gw, RecordingApi())  # type: ignore[arg-type]

    async def _run() -> None:
        chat = SimpleNamespace(id=99001, type="private")
        msg1 = FakeIncomingMessage("cho tôi xin nghỉ hôm nay")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg1, effective_chat=chat),
            FakeContext(),
        )
        msg2 = FakeIncomingMessage("phép năm, bận việc gia đình")
        await handlers.handle_message(
            FakeUpdate(effective_user=FakeUser(1003), effective_message=msg2, effective_chat=chat),
            FakeContext(),
        )

    asyncio.run(_run())
    assert len(recorded) == 2
    assert recorded[0][2] == {"thread_id": "tg_emp_003_99001"}
    assert recorded[1][2] == {"thread_id": "tg_emp_003_99001"}
