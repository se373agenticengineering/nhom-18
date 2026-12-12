"""Unit tests cho Hàng đợi phê duyệt Web & đồng nhất kết quả với Bot (UC-09/Web, Issue #70)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from opsagent.api.approvals import ApprovalService
from opsagent.api.runs_app import create_app
from opsagent.bot.client import InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import build_approval_keyboard
from opsagent.gateway.telegram import TelegramGateway, gateway_identity_provider
from opsagent.policy import audit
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

    async def edit_text(self, text: str, reply_markup: Any = None) -> None:
        self.text = text
        self.reply_markup = reply_markup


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
    callback_query: FakeCallbackQuery | None = None


@dataclass
class FakeContext:
    args: list[str] = field(default_factory=list)


def _setup_queue_env(tmp_path: Path) -> dict[str, Any]:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    # Bổ sung thêm scheduled_job và supplier_bank_change vào hàng đợi dùng chung (approvals.db)
    with closing(sqlite3.connect(db_dir / "approvals.db")) as conn:
        conn.execute(
            "INSERT INTO approvals "
            "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
            "status, created_at, decided_at, decision_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                "apr_job_0001",
                "run_job_0001",
                "scheduled_job",
                "Job báo cáo doanh thu mỗi 15 phút",
                json.dumps({"job_id": "job_fast_01", "cron": "*/15 * * * *"}),
                "emp_005",
                "emp_001",
                "pending_approval",
                "2026-10-28 10:15:00",
            ),
        )
        conn.execute(
            "INSERT INTO approvals "
            "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
            "status, created_at, decided_at, decision_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            (
                "apr_bank_0001",
                "run_bank_0001",
                "supplier_bank_change",
                "Cảnh báo đổi STK NCC: Công ty Cổ phần Sữa Đồng Xanh",
                json.dumps({"supplier_tax_code": "0000000001", "new_bank": "999988887777"}),
                "emp_005",
                "emp_004",
                "pending_approval",
                "2026-10-28 10:20:00",
            ),
        )
        conn.commit()

    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(
        json.dumps(
            {
                "mappings": {
                    "1001": "emp_001",
                    "1004": "emp_004",
                    "1005": "emp_005",
                    "1016": "emp_016",
                    "1017": "emp_017",
                }
            }
        ),
        encoding="utf-8",
    )
    audit_path = tmp_path / "audit.jsonl"
    resumed: list[tuple[str, str, str]] = []
    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=audit_path)
    apr_svc = ApprovalService(
        approvals_db=db_dir / "approvals.db",
        on_resume=lambda apr, ident, dec, note: resumed.append((apr["approval_id"], ident.user_id, dec)),
        audit_path=audit_path,
    )
    return {
        "db_dir": db_dir,
        "audit_path": audit_path,
        "resumed": resumed,
        "gw": gw,
        "apr_svc": apr_svc,
    }


def test_web_ui_renders_unified_approval_queue_for_all_four_kinds(tmp_path: Path) -> None:
    env = _setup_queue_env(tmp_path)
    app = create_app(RunService(allow_echo=True), dev=True, approval_service=env["apr_svc"])
    client = TestClient(app)

    # Giao diện web có đủ khu vực hàng đợi & 4 loại duyệt
    html = client.get("/")
    assert html.status_code == 200
    for marker in (
        "approval-queue",
        "/approvals",
        "leave_request",
        "payment_request",
        "scheduled_job",
        "supplier_bank_change",
    ):
        assert marker in html.text

    # emp_005 (người đề xuất) xem được cả payment_request, scheduled_job, supplier_bank_change trong 1 hàng đợi
    res_005 = client.get("/approvals", params={"status": "pending_approval"}, headers={"X-Dev-User-Id": "emp_005"})
    assert res_005.status_code == 200
    kinds_005 = {item["kind"] for item in res_005.json()["approvals"]}
    assert kinds_005 == {"payment_request", "scheduled_job", "supplier_bank_change"}

    # Lọc theo kind=supplier_bank_change
    filtered = client.get(
        "/approvals",
        params={"status": "pending_approval", "kind": "supplier_bank_change"},
        headers={"X-Dev-User-Id": "emp_004"},
    )
    assert [a["approval_id"] for a in filtered.json()["approvals"]] == ["apr_bank_0001"]

    # emp_016 thấy đơn nghỉ phép leave_request kèm tên người duyệt và người đề xuất
    res_016 = client.get(
        "/approvals",
        params={"status": "pending_approval", "kind": "leave_request"},
        headers={"X-Dev-User-Id": "emp_016"},
    )
    items_016 = res_016.json()["approvals"]
    assert [a["approval_id"] for a in items_016] == ["apr_leave_0001"]
    assert items_016[0]["approver_name"]
    assert items_016[0]["requested_by_name"]


def test_web_and_bot_approval_produce_identical_outcomes(tmp_path: Path) -> None:
    """AC #70: Duyệt trên web và trên bot đi qua cùng ApprovalService và cho cùng kết quả."""
    env_web = _setup_queue_env(tmp_path / "web")
    env_bot = _setup_queue_env(tmp_path / "bot")

    # 1. Web app (qua gateway_identity_provider)
    web_app = create_app(
        RunService(allow_echo=True),
        identity_provider=gateway_identity_provider(env_web["gw"], internal_secret="sec-web"),
        approval_service=env_web["apr_svc"],
    )
    web_client = TestClient(web_app)

    # 2. Bot app (qua cùng create_app + InternalApiClient)
    bot_app = create_app(
        RunService(allow_echo=True),
        identity_provider=gateway_identity_provider(env_bot["gw"], internal_secret="sec-bot"),
        approval_service=env_bot["apr_svc"],
    )
    bot_api = InternalApiClient(
        base_url="http://testserver",
        gateway_secret="sec-bot",
        transport=httpx.ASGITransport(app=bot_app),
    )
    bot_handlers = TelegramBotHandlers(env_bot["gw"], bot_api)

    # Sai người duyệt (emp_001 cố duyệt lệnh chi của emp_004) -> cả Web và Bot đều từ chối
    web_denied = web_client.post(
        "/approvals/apr_01JABC999SAMPLE/decision",
        json={"decision": "approved", "note": "Vượt cấp"},
        headers={"X-Gateway-Secret": "sec-web", "X-Telegram-User-Id": "1001"},
    )
    assert web_denied.status_code == 403

    async def _run_bot() -> None:
        card = FakeSentMessage(text="Thẻ duyệt", reply_markup=build_approval_keyboard("apr_01JABC999SAMPLE"))
        q_denied = FakeCallbackQuery(data="apr:a:apr_01JABC999SAMPLE", from_user=FakeUser(1001), message=card)
        await bot_handlers.handle_approval_callback(FakeUpdate(callback_query=q_denied), FakeContext())
        assert q_denied.answers[-1][1] is True

        q_ok = FakeCallbackQuery(data="apr:a:apr_01JABC999SAMPLE", from_user=FakeUser(1004), message=card)
        await bot_handlers.handle_approval_callback(FakeUpdate(callback_query=q_ok), FakeContext())
        assert q_ok.answers[-1][1] is False

    asyncio.run(_run_bot())

    # Đúng người duyệt (emp_004) duyệt trên Web
    web_ok = web_client.post(
        "/approvals/apr_01JABC999SAMPLE/decision",
        json={"decision": "approved", "note": ""},
        headers={"X-Gateway-Secret": "sec-web", "X-Telegram-User-Id": "1004"},
    )
    assert web_ok.status_code == 200
    assert web_ok.json()["approval"]["status"] == "approved"
    assert web_ok.json()["approval"]["approver_user_id"] == "emp_004"

    # So khớp kết quả cuối cùng giữa Web và Bot
    with closing(sqlite3.connect(env_web["db_dir"] / "approvals.db")) as c_web:
        web_status = c_web.execute("SELECT status FROM approvals WHERE approval_id = 'apr_01JABC999SAMPLE'").fetchone()[
            0
        ]
    with closing(sqlite3.connect(env_bot["db_dir"] / "approvals.db")) as c_bot:
        bot_status = c_bot.execute("SELECT status FROM approvals WHERE approval_id = 'apr_01JABC999SAMPLE'").fetchone()[
            0
        ]

    assert web_status == bot_status == "approved"
    assert env_web["resumed"] == env_bot["resumed"] == [("apr_01JABC999SAMPLE", "emp_004", "approved")]
    # Duyệt bằng nút trên web/bot là thao tác của người: audit phải ghi via="manual"
    decided = [r for r in audit.query(path=env_web["audit_path"]) if r.get("action") == "decide"]
    assert decided and all(audit.record_via(r) == "manual" for r in decided)
    assert audit.verify(path=env_web["audit_path"]).ok
    assert audit.verify(path=env_bot["audit_path"]).ok


def test_approval_queue_filters_and_hr_kind(tmp_path: Path) -> None:
    """Kiểm tra lọc kind trên HR branch, bộ lọc rỗng, và status=None."""
    from fastapi.testclient import TestClient

    from opsagent.api.approvals import ApprovalService
    from opsagent.api.runs_app import create_app
    from opsagent.service import RunService

    env = _setup_queue_env(tmp_path)

    class _FakeHr:
        def approvals(self, identity: dict[str, Any]) -> list[dict[str, Any]]:
            return [
                {
                    "approval_id": "apr_hr_001",
                    "kind": "leave_request",
                    "title": "Nghỉ phép 2 ngày",
                    "requested_by": "emp_003",
                    "approver_user_id": identity["user_id"],
                    "status": "pending_approval",
                    "created_at": "2026-10-28 09:00:00",
                    "payload": {"days": 2},
                }
            ]

    svc = ApprovalService(
        approvals_db=env["db_dir"] / "approvals.db", audit_path=env["audit_path"], hr_workflow=_FakeHr()
    )
    app = create_app(RunService(lambda *_a, **_kw: {"status": "done"}), dev=True, approval_service=svc)
    client = TestClient(app)

    hr_only = client.get("/approvals?kind=leave_request", headers={"x-dev-user-id": "emp_002"})
    assert hr_only.status_code == 200
    assert [a["approval_id"] for a in hr_only.json()["approvals"]] == ["apr_hr_001"]

    empty = client.get("/approvals?kind=nonexistent_kind", headers={"x-dev-user-id": "emp_002"})
    assert empty.status_code == 200
    assert empty.json()["approvals"] == []

    all_statuses = client.get("/approvals", headers={"x-dev-user-id": "emp_004"})
    assert all_statuses.status_code == 200
    assert len(all_statuses.json()["approvals"]) >= 2
