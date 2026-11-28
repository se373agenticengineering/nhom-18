"""Integration test cho Telegram bot adapter (#64) qua API nội bộ `/runs` + SSE."""

from __future__ import annotations

import ast
import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from opsagent.api.demo_agent import RuleBasedDemoLLM, create_demo_backend_app
from opsagent.bot.client import InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import ChatMessenger, build_approval_keyboard
from opsagent.gateway.telegram import TelegramGateway
from scripts.seed import ROOT, seed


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
    ) -> dict[str, Any]:
        _ = (submitted_at, request_approval)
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


@pytest.fixture()
def bot_stack(tmp_path: Path) -> dict[str, Any]:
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
        llm=RuleBasedDemoLLM(),
        hr_workflow=hr_wf,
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
        assert "6.500.000" not in staff_secret.replies[0].text
        assert "hr-05-khung-luong-2026" not in staff_secret.replies[0].text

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
