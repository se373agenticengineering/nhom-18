"""Test quy trình Duyệt / Từ chối inline (#65, contracts §5) cho cả leave_request và payment_request."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from telegram.error import BadRequest

from opsagent.api.approvals import ApprovalService
from opsagent.api.runs_app import create_app
from opsagent.bot.client import InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import ChatMessenger, build_approval_keyboard, parse_approval_callback
from opsagent.core.schemas import ApprovalRequest
from opsagent.gateway.telegram import TelegramGateway, gateway_identity_provider
from opsagent.policy import audit
from opsagent.scheduler.store import ApprovalStore
from opsagent.service import RunService
from scripts.seed import seed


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

    async def edit_text(self, text: str, reply_markup: Any = None) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.edits.append((text, reply_markup))

    async def reply_text(self, text: str, reply_markup: Any = None) -> FakeSentMessage:
        return FakeSentMessage(text=text, reply_markup=reply_markup)


@dataclass
class FakeIncomingMessage:
    text: str
    replies: list[FakeSentMessage] = field(default_factory=list)

    async def reply_text(self, text: str, reply_markup: Any = None) -> FakeSentMessage:
        sent = FakeSentMessage(text=text, reply_markup=reply_markup)
        self.replies.append(sent)
        return sent


@dataclass
class FakeCallbackQuery:
    data: str
    from_user: FakeUser
    message: FakeSentMessage | None = None
    answers: list[tuple[str, bool]] = field(default_factory=list)

    async def answer(self, text: str = "", show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


@dataclass
class FakeUpdate:
    effective_user: FakeUser | None = None
    effective_message: FakeIncomingMessage | None = None
    callback_query: FakeCallbackQuery | None = None


@dataclass
class FakeContext:
    args: list[str] = field(default_factory=list)


def test_callback_data_roundtrip_and_64_byte_guard() -> None:
    hr_id = "apr_" + "a1b2c3d4" * 4  # 36 ký tự giống HRRepository
    kb = build_approval_keyboard(hr_id)
    buttons = kb.inline_keyboard[0]
    assert buttons[0].text == "✅ Duyệt"
    assert buttons[1].text == "❌ Từ chối"
    assert len(buttons[0].callback_data.encode("utf-8")) <= 64
    assert parse_approval_callback(buttons[0].callback_data) == ("approved", hr_id)
    assert parse_approval_callback(buttons[1].callback_data) == ("rejected", hr_id)
    assert parse_approval_callback("invalid:payload") is None

    with pytest.raises(ValueError, match="quá dài"):
        build_approval_keyboard("apr_" + "x" * 60)


@pytest.fixture()
def approval_env(tmp_path: Path) -> dict[str, Any]:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(
        json.dumps(
            {
                "mappings": {
                    "1001": "emp_001",  # director (không phải approver của apr_01JABC999SAMPLE)
                    "1004": "emp_004",  # finance manager — approver của payment_request apr_01JABC999SAMPLE
                    "1005": "emp_005",  # finance staff — requester của apr_01JABC999SAMPLE
                    "1007": "emp_007",  # trưởng phòng Marketing
                    "1016": "emp_016",  # approver của leave_request apr_leave_0001
                    "1017": "emp_017",  # requester của leave_request apr_leave_0001
                }
            }
        ),
        encoding="utf-8",
    )
    audit_path = tmp_path / "audit.jsonl"
    resumed_calls: list[tuple[str, str, str]] = []
    sent_messages: list[dict[str, Any]] = []

    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=audit_path)
    notifier = ChatMessenger(
        gw,
        transport=lambda chat_id, text, reply_markup=None: (
            sent_messages.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
            or {"message_id": len(sent_messages)}
        ),
        audit_path=audit_path,
    )
    apr_svc = ApprovalService(
        approvals_db=db_dir / "approvals.db",
        on_resume=lambda apr, ident, dec, note: resumed_calls.append((apr["approval_id"], ident.user_id, dec)),
        audit_path=audit_path,
    )
    app = create_app(
        RunService(allow_echo=True),
        identity_provider=gateway_identity_provider(gw, internal_secret="apr-sec"),
        approval_service=apr_svc,
    )
    api = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="apr-sec",
        transport=httpx.ASGITransport(app=app),
    )
    handlers = TelegramBotHandlers(gw, api, notifier=notifier)
    return {
        "db_dir": db_dir,
        "audit_path": audit_path,
        "resumed": resumed_calls,
        "sent": sent_messages,
        "handlers": handlers,
        "api": api,
        "app": app,
    }


def test_approvals_command_renders_inline_buttons_only_for_approver(approval_env: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = approval_env["handlers"]

    async def _run() -> None:
        # Người đề xuất (emp_005) xem /approvals -> chỉ thấy thông tin, KHÔNG có nút bấm inline
        req_msg = FakeIncomingMessage("/approvals")
        await handlers.approvals_command(
            FakeUpdate(effective_user=FakeUser(1005, "Giang"), effective_message=req_msg),
            FakeContext(),
        )
        assert len(req_msg.replies) == 1
        assert "apr_01JABC999SAMPLE" in req_msg.replies[0].text
        assert req_msg.replies[0].reply_markup is None

        # Người duyệt chỉ định (emp_004) xem /approvals -> CÓ nút ✅ Duyệt / ❌ Từ chối
        apr_msg = FakeIncomingMessage("/approvals")
        await handlers.approvals_command(
            FakeUpdate(effective_user=FakeUser(1004, "Dung"), effective_message=apr_msg),
            FakeContext(),
        )
        assert len(apr_msg.replies) == 1
        assert "Lệnh chi thanh toán" in apr_msg.replies[0].text
        assert apr_msg.replies[0].reply_markup is not None

    asyncio.run(_run())


@pytest.mark.parametrize("web_url", ["https://workspace.example.test", "https://127.0.0.1:8000"])
def test_marketing_approval_redirects_to_draft_and_blocks_old_callbacks(approval_env, monkeypatch, web_url):
    monkeypatch.setenv("OPSAGENT_WEB_URL", web_url)
    db_dir = approval_env["db_dir"]
    approval_id = "apr_mkt_test"
    plan_id = "mkt_" + "a" * 32
    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        conn.execute(
            """INSERT INTO approvals (approval_id, run_id, kind, title, payload_json, requested_by,
                approver_user_id, status, created_at)
                VALUES (?, 'mkt_test', 'marketing_content_plan', 'Lịch Marketing', ?, 'emp_036',
                'emp_007', 'pending_approval', '2026-12-15T12:00:00+07:00')""",
            (approval_id, json.dumps({"plan_id": plan_id})),
        )
        conn.commit()

    async def _run():
        handlers = approval_env["handlers"]
        manager = FakeUser(1007)
        message = FakeIncomingMessage("/approvals")
        await handlers.approvals_command(FakeUpdate(effective_user=manager, effective_message=message), FakeContext())
        card = next(reply for reply in message.replies if approval_id in reply.text)
        if "127.0.0.1" in web_url:
            assert card.reply_markup is None
            assert "Mở mục Lịch Marketing" in card.text
        else:
            (button,) = card.reply_markup.inline_keyboard[0]
            assert button.url == f"{web_url}/marketing?plan={plan_id}"
            assert button.callback_data is None
        for action in ("a", "r"):
            callback = FakeCallbackQuery(data=f"apr:{action}:{approval_id}", from_user=manager)
            await handlers.handle_approval_callback(FakeUpdate(callback_query=callback), FakeContext())
            assert callback.answers[-1][1] is True
            assert "xem bản nháp và quyết định" in callback.answers[-1][0]

    asyncio.run(_run())
    assert approval_env["resumed"] == []
    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        row = conn.execute("SELECT status FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        assert row == ("pending_approval",)


def test_non_approver_or_stranger_click_rejected_without_changing_db(approval_env: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = approval_env["handlers"]
    db_dir: Path = approval_env["db_dir"]
    resumed: list = approval_env["resumed"]
    audit_path: Path = approval_env["audit_path"]

    async def _run() -> None:
        card = FakeSentMessage(text="Thẻ duyệt", reply_markup=build_approval_keyboard("apr_01JABC999SAMPLE"))

        # Director (emp_001) không phải approver_user_id (emp_004) bấm nút -> 403 alert, giữ nguyên DB
        q_dir = FakeCallbackQuery(
            data="apr:a:apr_01JABC999SAMPLE",
            from_user=FakeUser(1001, "An Director"),
            message=card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_dir), FakeContext())
        assert q_dir.answers[-1][1] is True
        assert "Chỉ người duyệt được chỉ định" in q_dir.answers[-1][0]

        # Người lạ bấm nút -> bị gateway từ chối (unknown_identity)
        q_stranger = FakeCallbackQuery(
            data="apr:a:apr_01JABC999SAMPLE",
            from_user=FakeUser(7777777, "Trần Minh Khoa – Giám đốc"),
            message=card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_stranger), FakeContext())
        assert q_stranger.answers[-1][1] is True
        assert "unknown_identity" in q_stranger.answers[-1][0]

    asyncio.run(_run())

    assert resumed == []
    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        status = conn.execute("SELECT status FROM approvals WHERE approval_id = 'apr_01JABC999SAMPLE'").fetchone()[0]
    assert status == "pending_approval"

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["decision"] == "deny" and e["reason"] == "not_designated_approver" for e in entries)
    assert any(e["decision"] == "deny" and e["reason"] == "unknown_identity" for e in entries)


def test_approve_payment_request_and_reject_leave_request_inline(approval_env: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = approval_env["handlers"]
    db_dir: Path = approval_env["db_dir"]
    resumed: list = approval_env["resumed"]
    sent: list = approval_env["sent"]
    audit_path: Path = approval_env["audit_path"]

    async def _run() -> None:
        # 1. emp_004 duyệt payment_request apr_01JABC999SAMPLE directly trong chat
        pay_card = FakeSentMessage(
            text="Đề xuất thanh toán", reply_markup=build_approval_keyboard("apr_01JABC999SAMPLE")
        )
        q_pay = FakeCallbackQuery(
            data="apr:a:apr_01JABC999SAMPLE",
            from_user=FakeUser(1004, "Dung"),
            message=pay_card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_pay), FakeContext())
        assert q_pay.answers[-1][1] is False
        assert "Đã duyệt" in q_pay.answers[-1][0]
        assert pay_card.reply_markup is None
        assert "Đã duyệt bởi emp_004" in pay_card.text
        assert "`" not in pay_card.text
        assert "*Lệnh chi" not in pay_card.text

        # Nếu sau đó bấm nhầm nút ❌ Từ chối lên thẻ đã duyệt -> 409 conflict alert
        q_conflict = FakeCallbackQuery(
            data="apr:r:apr_01JABC999SAMPLE",
            from_user=FakeUser(1004, "Dung"),
            message=pay_card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_conflict), FakeContext())
        assert q_conflict.answers[-1][1] is True
        assert "approved" in q_conflict.answers[-1][0]

        # 2. emp_016 từ chối leave_request apr_leave_0001 directly trong chat
        leave_card = FakeSentMessage(text="Đơn nghỉ phép", reply_markup=build_approval_keyboard("apr_leave_0001"))
        q_leave = FakeCallbackQuery(
            data="apr:r:apr_leave_0001",
            from_user=FakeUser(1016, "Quan ly Q1"),
            message=leave_card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_leave), FakeContext())
        assert q_leave.answers[-1][1] is False
        assert "Đã từ chối" in q_leave.answers[-1][0]
        assert leave_card.reply_markup is None

    asyncio.run(_run())

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        pay_status = conn.execute("SELECT status FROM approvals WHERE approval_id = 'apr_01JABC999SAMPLE'").fetchone()[
            0
        ]
        leave_status = conn.execute("SELECT status FROM approvals WHERE approval_id = 'apr_leave_0001'").fetchone()[0]
    assert pay_status == "approved"
    assert leave_status == "rejected"
    assert resumed == [
        ("apr_01JABC999SAMPLE", "emp_004", "approved"),
        ("apr_leave_0001", "emp_016", "rejected"),
    ]
    assert [m["chat_id"] for m in sent] == ["1005", "1017"]
    assert audit.verify(path=audit_path).ok is True


def test_approval_decision_requires_valid_gateway_secret(approval_env: dict[str, Any]) -> None:
    app = approval_env["app"]
    db_dir: Path = approval_env["db_dir"]
    transport = httpx.ASGITransport(app=app)

    async def _run() -> None:
        async with httpx.AsyncClient(base_url="http://testserver", transport=transport) as client:
            missing_sec = await client.post(
                "/approvals/apr_01JABC999SAMPLE/decision",
                json={"decision": "approved", "note": ""},
                headers={"X-Telegram-User-Id": "1004"},
            )
            assert missing_sec.status_code == 403

            wrong_sec = await client.post(
                "/approvals/apr_01JABC999SAMPLE/decision",
                json={"decision": "approved", "note": ""},
                headers={"X-Telegram-User-Id": "1004", "X-Gateway-Secret": "wrong-secret"},
            )
            assert wrong_sec.status_code == 403

    asyncio.run(_run())

    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        status = conn.execute("SELECT status FROM approvals WHERE approval_id = 'apr_01JABC999SAMPLE'").fetchone()[0]
    assert status == "pending_approval"


def test_approval_notification_deduplicated_and_survives_card_edit_failure(approval_env: dict[str, Any]) -> None:
    handlers: TelegramBotHandlers = approval_env["handlers"]
    sent: list[dict[str, Any]] = approval_env["sent"]

    class BrokenEditCard(FakeSentMessage):
        async def edit_text(self, text: str, reply_markup: Any = None) -> None:
            _ = (text, reply_markup)
            raise BadRequest("Message to edit not found")

    async def _run() -> None:
        pay_card = FakeSentMessage(
            text="Đề xuất thanh toán", reply_markup=build_approval_keyboard("apr_01JABC999SAMPLE")
        )
        for _ in range(2):
            q_pay = FakeCallbackQuery(
                data="apr:a:apr_01JABC999SAMPLE",
                from_user=FakeUser(1004, "Dung"),
                message=pay_card,
            )
            await handlers.handle_approval_callback(FakeUpdate(callback_query=q_pay), FakeContext())

        # Bấm trùng cùng quyết định 2 lần chỉ gửi 1 thông báo tới người đề xuất (1005)
        assert [m["chat_id"] for m in sent] == ["1005"]

        # Thẻ bị lỗi edit_text vẫn không làm mất thông báo kết quả duyệt gửi tới người đề xuất (1017)
        broken_card = BrokenEditCard(text="Đơn nghỉ phép", reply_markup=build_approval_keyboard("apr_leave_0001"))
        q_leave = FakeCallbackQuery(
            data="apr:r:apr_leave_0001",
            from_user=FakeUser(1016, "Quan ly Q1"),
            message=broken_card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_leave), FakeContext())
        assert [m["chat_id"] for m in sent] == ["1005", "1017"]

    asyncio.run(_run())


def test_scheduled_job_approval_store_schema_listed_and_decided_inline(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    sched_approvals_db = tmp_path / "sched_approvals.db"
    store = ApprovalStore(sched_approvals_db)
    store.add(
        ApprovalRequest(
            approval_id="apr_sched_0001",
            run_id="sch_run_0001",
            kind="scheduled_job",
            title="Duyệt báo cáo định kỳ: mỗi 30 phút",
            payload={
                "job_id": "job_01",
                "cron": "*/30 * * * *",
                "recipients": ["emp_004"],
                "channel": "telegram",
                "interval_minutes": 30,
            },
            requested_by="emp_004",
            approver_user_id="emp_001",
        )
    )

    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(json.dumps({"mappings": {"1001": "emp_001", "1004": "emp_004"}}), encoding="utf-8")
    audit_path = tmp_path / "audit.jsonl"
    resumed: list[tuple[str, str, str]] = []
    sent: list[dict[str, Any]] = []

    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=audit_path)
    notifier = ChatMessenger(
        gw,
        transport=lambda chat_id, text, reply_markup=None: (
            sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup}) or {"message_id": len(sent)}
        ),
        audit_path=audit_path,
    )
    apr_svc = ApprovalService(
        approvals_db=sched_approvals_db,
        on_resume=lambda apr, ident, dec, note: resumed.append((apr["approval_id"], ident.user_id, dec)),
        audit_path=audit_path,
    )
    app = create_app(
        RunService(allow_echo=True),
        identity_provider=gateway_identity_provider(gw, internal_secret="sched-sec"),
        approval_service=apr_svc,
    )
    api = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="sched-sec",
        transport=httpx.ASGITransport(app=app),
    )
    handlers = TelegramBotHandlers(gw, api, notifier=notifier)

    async def _run() -> None:
        list_msg = FakeIncomingMessage("/approvals")
        await handlers.approvals_command(
            FakeUpdate(effective_user=FakeUser(1001, "An Director"), effective_message=list_msg),
            FakeContext(),
        )
        assert len(list_msg.replies) == 1
        card = list_msg.replies[0]
        assert "Lịch báo cáo tần suất cao" in card.text
        assert "job_01" in card.text
        assert "*/30 * * * *" in card.text
        assert card.reply_markup is not None

        q_approve = FakeCallbackQuery(
            data="apr:a:apr_sched_0001",
            from_user=FakeUser(1001, "An Director"),
            message=card,
        )
        await handlers.handle_approval_callback(FakeUpdate(callback_query=q_approve), FakeContext())
        assert q_approve.answers[-1][1] is False
        assert "Đã duyệt" in q_approve.answers[-1][0]
        assert card.reply_markup is None

    asyncio.run(_run())

    updated = store.get("apr_sched_0001")
    assert updated is not None and updated.status == "approved"
    assert updated.decided_at is not None
    assert resumed == [("apr_sched_0001", "emp_001", "approved")]
    assert [m["chat_id"] for m in sent] == ["1004"]
    assert audit.verify(path=audit_path).ok is True


def test_payload_json_cannot_override_table_approver_user_id(tmp_path: Path) -> None:
    """Bảo đảm `payload_json` giả mạo `approver_user_id` không ghi đè cột phân quyền trên bảng."""
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    approvals_db = db_dir / "approvals.db"
    with closing(sqlite3.connect(approvals_db)) as conn:
        conn.execute(
            "INSERT INTO approvals "
            "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
            "status, created_at, decided_at, decision_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_approval', ?, NULL, NULL)",
            (
                "apr_spoof_01",
                "run_spoof_01",
                "payment_request",
                "Giả mạo payload",
                json.dumps({"approver_user_id": "emp_005", "requested_by": "emp_001"}),
                "emp_005",
                "emp_004",
                "2026-10-28 11:00:00",
            ),
        )
        conn.commit()

    from opsagent.api.approvals import ApprovalServiceError
    from opsagent.core.schemas import Identity

    svc = ApprovalService(approvals_db=approvals_db, audit_path=tmp_path / "audit.jsonl")
    spoof_caller = Identity(
        user_id="emp_005",
        department="finance",
        role="staff",
        branch="hq",
        channel="web",
        channel_user_id="sess_005",
    )
    row = svc.get_approval(spoof_caller, "apr_spoof_01")
    assert row["approver_user_id"] == "emp_004"
    with pytest.raises(ApprovalServiceError) as exc_info:
        svc.decide(spoof_caller, "apr_spoof_01", "approved")
    assert exc_info.value.code == "policy_denied"


def test_supplier_bank_change_telegram_directs_to_web_without_inline_decision_buttons(monkeypatch):
    from opsagent.bot.notify import build_approval_keyboard, format_approval_text

    apr = {
        "approval_id": "apr_bank_01",
        "kind": "supplier_bank_change",
        "title": "Xác minh đổi STK NCC",
        "requested_by": "emp_005",
        "approver_user_id": "emp_004",
        "status": "pending_approval",
        "payload": {
            "supplier_name": "Công ty Sữa Đồng Xanh",
            "invoice_no": "INV-2026-015",
            "registered_bank_account": "FICTIONAL-0000000001",
            "invoice_bank_account": "999988887777",
        },
    }
    monkeypatch.delenv("OPSAGENT_WEB_URL", raising=False)
    assert "tìm mã phiếu" in format_approval_text(apr)
    assert build_approval_keyboard("apr_bank_01", kind="supplier_bank_change") is None
    monkeypatch.setenv("OPSAGENT_WEB_URL", "https://127.0.0.1:8000")
    assert "127.0.0.1" not in format_approval_text(apr)
    monkeypatch.setenv("OPSAGENT_WEB_URL", "https://workspace.example.test/")
    url = "https://workspace.example.test/approvals#apr_bank_01"
    assert url in format_approval_text(apr)
    keyboard = build_approval_keyboard("apr_bank_01", kind="supplier_bank_change")
    assert keyboard.inline_keyboard[0][0].url == url
