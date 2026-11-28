"""Test cho `send_chat_message` / `ChatMessenger` (#66, contracts §6, UC-06)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from opsagent.bot.notify import (
    MAX_MESSAGES_PER_MINUTE,
    ChatMessenger,
    RateLimitError,
    RecipientDeniedError,
    SendError,
    configure_default_messenger,
    httpx_telegram_transport,
    send_chat_message,
    split_telegram_text,
)
from opsagent.core.schemas import Identity
from opsagent.core.tools import Tool
from opsagent.gateway.telegram import TelegramGateway
from opsagent.policy import audit
from scripts.seed import seed


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def messenger_env(tmp_path: Path) -> dict[str, Any]:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute(
            "INSERT INTO employees (employee_id, name, department, role, branch, email, phone, "
            "telegram_id, status, joined_date, manager_id) "
            "VALUES ('emp_inactive', 'Cựu NV', 'ops', 'staff', 'q1', 'ex@gomoc.example', "
            "'FICTIONAL-EX', NULL, 'inactive', '2026-01-01', 'emp_001')"
        )
        conn.commit()

    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(
        json.dumps(
            {
                "mappings": {
                    "1001": "emp_001",
                    "1004": "emp_004",
                    "1999": "emp_inactive",
                }
            }
        ),
        encoding="utf-8",
    )
    audit_path = tmp_path / "audit.jsonl"
    clock = FakeClock()
    sent: list[dict[str, Any]] = []
    gw = TelegramGateway(db_path=db_dir / "hr.db", mapping_path=mapping_path, audit_path=audit_path)
    messenger = ChatMessenger(
        gw,
        transport=lambda chat_id, text, reply_markup=None: (
            sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup}) or {"message_id": len(sent)}
        ),
        clock=clock,
        audit_path=audit_path,
    )
    sender_identity = Identity(
        user_id="emp_001",
        department="ops",
        role="director",
        branch="hq",
        channel="scheduler",
        channel_user_id="scheduler:uc06",
    )
    return {
        "messenger": messenger,
        "gw": gw,
        "clock": clock,
        "sent": sent,
        "audit_path": audit_path,
        "sender_identity": sender_identity,
        "tmp_path": tmp_path,
    }


def test_send_uc06_report_to_registered_employee_and_audit_without_body(messenger_env: dict[str, Any]) -> None:
    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list = messenger_env["sent"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]

    secret_body = "BÁO CÁO ĐỊNH KỲ TỒN KHO: SKU ca_phe_hat còn 2kg"
    res = messenger.send(sender, "emp_004", secret_body, run_id="run_uc06_01")
    assert res["sent"] is True
    assert res["user_id"] == "emp_004"
    assert sent == [{"chat_id": "1004", "text": secret_body, "reply_markup": None}]

    raw_audit = audit_path.read_text(encoding="utf-8")
    assert secret_body not in raw_audit
    entry = json.loads(raw_audit.strip().splitlines()[0])
    assert entry["tool"] == "send_chat_message"
    assert entry["agent"] == "scheduler"
    assert entry["decision"] == "allow"
    assert entry["reason"] == "to:emp_004"
    vr = audit.verify(path=audit_path)
    assert vr.ok and vr.lines == 1


def test_refuses_external_inactive_unregistered_and_empty(messenger_env: dict[str, Any]) -> None:
    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list = messenger_env["sent"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]

    # Người ngoài công ty
    with pytest.raises(RecipientDeniedError) as exc_ext:
        messenger.send(sender, "external_partner_99", "hello", run_id="run_ext")
    assert exc_ext.value.retryable is False

    # Nhân viên đã nghỉ việc
    with pytest.raises(RecipientDeniedError):
        messenger.send(sender, "emp_inactive", "hello", run_id="run_inact")

    # Nhân viên nội bộ active nhưng chưa đăng ký Telegram (emp_005 chưa có trong mapping)
    with pytest.raises(RecipientDeniedError):
        messenger.send(sender, "emp_005", "hello", run_id="run_unreg")

    # Người gửi không phải nhân viên đang hoạt động
    bad_sender = Identity(
        user_id="outsider",
        department="ops",
        role="staff",
        branch="hq",
        channel="telegram",
        channel_user_id="999",
    )
    with pytest.raises(RecipientDeniedError):
        messenger.send(bad_sender, "emp_004", "hello", run_id="run_badsender")

    # Nội dung rỗng
    with pytest.raises(SendError) as exc_empty:
        messenger.send(sender, "emp_004", "   ", run_id="run_empty")
    assert exc_empty.value.retryable is False

    assert sent == []
    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    reasons = [e["reason"] for e in entries]
    assert reasons == [
        "recipient_not_internal",
        "recipient_not_internal",
        "recipient_not_registered",
        "unknown_identity",
        "empty_message",
    ]
    assert all(e["decision"] == "deny" for e in entries)
    vr = audit.verify(path=audit_path)
    assert vr.ok and vr.lines == 5


def test_rate_limit_20_per_minute_and_window_recovery(messenger_env: dict[str, Any]) -> None:
    """AC #66: giới hạn ≤ 20 tin/phút; tin thứ 21 bị chặn và ghi audit `rate_limit_exceeded`."""
    messenger: ChatMessenger = messenger_env["messenger"]
    clock: FakeClock = messenger_env["clock"]
    sent: list = messenger_env["sent"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]

    assert MAX_MESSAGES_PER_MINUTE == 20
    for i in range(20):
        messenger.send(sender, "emp_004", f"Báo cáo #{i + 1}")
        clock.advance(1.0)
    assert len(sent) == 20

    # Tại t=120.0 (trong cửa sổ 60s tính từ t=100.0): tin thứ 21 phải bị RateLimitError (retryable=True)
    with pytest.raises(RateLimitError) as exc_rl:
        messenger.send(sender, "emp_004", "Tin thứ 21")
    assert exc_rl.value.retryable is True
    assert len(sent) == 20

    # Qua 61s tổng kể từ lần đầu -> slot cũ hết hạn -> gửi lại được
    clock.advance(42.0)
    messenger.send(sender, "emp_004", "Tin sau khi hồi cửa sổ")
    assert len(sent) == 21

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["decision"] == "deny" and e["reason"] == "rate_limit_exceeded" for e in entries)
    vr = audit.verify(path=audit_path)
    assert vr.ok and vr.lines == 22


def test_long_message_splitting_and_tool_and_uc06_chat_sender_parity(messenger_env: dict[str, Any]) -> None:
    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list = messenger_env["sent"]
    sender: Identity = messenger_env["sender_identity"]
    tmp_path: Path = messenger_env["tmp_path"]

    long_text = "\n".join(f"Dòng {i}: " + ("x" * 100) for i in range(50))
    chunks = split_telegram_text(long_text)
    assert len(chunks) >= 2
    assert all(len(c) <= 4096 for c in chunks)

    # Tool interface (`opsagent.core.tools.Tool`) — ẩn `identity` khỏi schema JSON
    agents_dir = tmp_path / "agents"
    (agents_dir / "orchestrator").mkdir(parents=True)
    (agents_dir / "orchestrator" / "agent.yaml").write_text(
        "name: orchestrator\ndepartment: orchestrator\ntools: [send_chat_message]\n",
        encoding="utf-8",
    )
    configure_default_messenger(messenger)
    try:
        tool_obj = Tool(send_chat_message)
        assert tool_obj.name == "send_chat_message"
        assert "identity" not in tool_obj.parameters_schema["properties"]
        tool_res = tool_obj.run(
            sender,
            {"user_id": "emp_004", "text": long_text},
            agent_dept="orchestrator",
            agents_dir=agents_dir,
        )
        assert tool_res.status == "ok"
        assert tool_res.data["sent"] is True
        assert tool_res.data["chunks"] == len(chunks)
        assert len(sent) == len(chunks)

        # UC-06 ChatSender interface (`Callable[[Identity, str, str], None]`)
        chat_sender = messenger.as_chat_sender()
        assert chat_sender(sender, "emp_001", "Báo cáo ca sáng đã sẵn sàng.") is None
        assert sent[-1]["chat_id"] == "1001"
    finally:
        configure_default_messenger(None)


def test_httpx_telegram_transport_maps_status_codes_without_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def make_client(status_code: int, payload: dict[str, Any]):
        def _post(url: str, json: dict, timeout: float):
            _ = (url, json, timeout)
            return httpx.Response(status_code=status_code, json=payload)

        return _post

    monkeypatch.setattr(httpx, "post", make_client(200, {"ok": True, "result": {"message_id": 77}}))
    tr = httpx_telegram_transport("fake-token")
    assert tr("1001", "Xin chào") == {"message_id": 77}

    monkeypatch.setattr(httpx, "post", make_client(429, {"ok": False}))
    with pytest.raises(SendError) as e_429:
        tr("1001", "Xin chào")
    assert e_429.value.retryable is True

    monkeypatch.setattr(httpx, "post", make_client(400, {"ok": False}))
    with pytest.raises(SendError) as e_400:
        tr("1001", "Xin chào")
    assert e_400.value.retryable is False
