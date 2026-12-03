"""Test cho `send_chat_message` / `ChatMessenger` (#66, contracts §6, UC-06)."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from opsagent.api.demo_agent import create_uc06_report_workflow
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
from opsagent.core.schemas import Identity, ScheduledJob
from opsagent.core.tools import Tool
from opsagent.gateway.telegram import TelegramGateway
from opsagent.policy import audit
from opsagent.scheduler.channel import SendError as SchedulerSendError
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
        "db_dir": db_dir,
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


def test_telegram_mapping_conflict_refuses_wrong_recipient(messenger_env: dict[str, Any]) -> None:
    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list = messenger_env["sent"]
    sender: Identity = messenger_env["sender_identity"]
    db_dir: Path = messenger_env["db_dir"]

    # Xung đột: SQLite gán emp_001 dùng telegram_id '1004', trong khi mapping JSON gán '1004' -> 'emp_004'.
    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute("UPDATE employees SET telegram_id = '1004' WHERE employee_id = 'emp_001'")
        conn.commit()

    with pytest.raises(RecipientDeniedError):
        messenger.send(sender, "emp_004", "Báo cáo lương riêng", run_id="run_conflict")
    assert sent == []


def test_audit_failure_blocks_send_and_allow_written_before_transport(
    messenger_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gw: TelegramGateway = messenger_env["gw"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]

    observed_before_return: list[str] = []

    def check_transport(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        _ = (chat_id, text, reply_markup)
        observed_before_return.append(audit_path.read_text(encoding="utf-8"))
        return {"message_id": 1}

    m_ok = ChatMessenger(gw, transport=check_transport, audit_path=audit_path)
    m_ok.send(sender, "emp_004", "Kiểm tra ghi audit trước khi gửi", run_id="run_pre_audit")
    assert len(observed_before_return) == 1
    assert '"decision": "allow"' in observed_before_return[0]

    sent_fail: list[Any] = []

    def broken_audit(**kwargs: Any) -> None:
        _ = kwargs
        raise OSError("disk full")

    monkeypatch.setattr(audit, "append", broken_audit)
    m_fail = ChatMessenger(
        gw,
        transport=lambda chat_id, text, reply_markup=None: sent_fail.append((chat_id, text)),
        audit_path=audit_path,
    )
    with pytest.raises(SendError) as exc_audit:
        m_fail.send(sender, "emp_004", "Không được phép gửi khi audit hỏng", run_id="run_audit_fail")
    assert exc_audit.value.retryable is False
    assert sent_fail == []


def test_caller_agent_allowlist_and_audit_agent_name(messenger_env: dict[str, Any]) -> None:
    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list = messenger_env["sent"]
    audit_path: Path = messenger_env["audit_path"]

    staff_sender = Identity(
        user_id="emp_004",
        department="finance",
        role="manager",
        branch="hq",
        channel="telegram",
        channel_user_id="1004",
    )

    with pytest.raises(RecipientDeniedError):
        messenger.send(staff_sender, "emp_001", "Xin chào giám đốc", caller_agent="finance")
    with pytest.raises(RecipientDeniedError):
        messenger.send(staff_sender, "emp_001", "Không rõ agent gọi")
    assert sent == []

    messenger.send(staff_sender, "emp_001", "Thông báo từ orchestrator", caller_agent="orchestrator")
    messenger.send(staff_sender, "emp_001", "Thông báo từ bot", caller_agent="bot")
    assert len(sent) == 2

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert entries[0]["decision"] == "deny"
    assert entries[0]["agent"] == "finance"
    assert entries[0]["reason"] == "agent_not_allowed:finance"
    assert entries[1]["decision"] == "deny"
    assert entries[1]["reason"] == "agent_not_allowed:unknown"
    assert entries[2]["decision"] == "allow"
    assert entries[2]["agent"] == "orchestrator"
    assert entries[3]["decision"] == "allow"
    assert entries[3]["agent"] == "bot"


def test_rate_limit_counts_chunks_and_isolates_senders(messenger_env: dict[str, Any]) -> None:
    gw: TelegramGateway = messenger_env["gw"]
    clock: FakeClock = messenger_env["clock"]
    audit_path: Path = messenger_env["audit_path"]
    sent: list = []

    messenger = ChatMessenger(
        gw,
        transport=lambda chat_id, text, reply_markup=None: sent.append((chat_id, text)) or {"message_id": len(sent)},
        max_per_minute=4,
        clock=clock,
        audit_path=audit_path,
    )

    orch_sender = Identity(
        user_id="emp_001",
        department="ops",
        role="director",
        branch="hq",
        channel="telegram",
        channel_user_id="1001",
    )
    sched_sender = Identity(
        user_id="emp_004",
        department="finance",
        role="manager",
        branch="hq",
        channel="scheduler",
        channel_user_id="scheduler:uc06",
    )

    long_3_chunks = ("A" * 4090) + "\n" + ("B" * 4090) + "\n" + ("C" * 100)
    res = messenger.send(orch_sender, "emp_004", long_3_chunks, caller_agent="orchestrator")
    assert res["chunks"] == 3
    assert len(sent) == 3

    # Còn 1 slot cho bucket orchestrator:emp_001 -> tin 2 chunk phải bị chặn
    long_2_chunks = ("D" * 4090) + "\n" + ("E" * 100)
    with pytest.raises(RateLimitError):
        messenger.send(orch_sender, "emp_004", long_2_chunks, caller_agent="orchestrator")

    # Người gửi / job khác (scheduler:emp_004) vẫn có bucket riêng và gửi được bình thường
    messenger.send(sched_sender, "emp_001", "Báo cáo UC-06 không bị spam của người khác chặn")
    assert len(sent) == 4


def test_httpx_transport_redacts_bot_token_from_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_token = "123456:SECRET_TOK_XYZ"

    def fake_post(url: str, json: dict, timeout: float):
        _ = (json, timeout)
        raise httpx.ConnectError(f"failed connecting to {url}")

    monkeypatch.setattr(httpx, "post", fake_post)
    tr = httpx_telegram_transport(secret_token)
    with pytest.raises(SendError) as exc_info:
        tr("1001", "Xin chào")
    assert secret_token not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)


def test_as_chat_sender_uses_scheduler_send_error_and_retry_flow(
    messenger_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gw: TelegramGateway = messenger_env["gw"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]

    class StubSchedulerSendError(Exception):
        def __init__(self, message: str, retryable: bool = False) -> None:
            super().__init__(message)
            self.retryable = retryable

    stub_chan = ModuleType("opsagent.scheduler.channel")
    stub_chan.SendError = StubSchedulerSendError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "opsagent.scheduler.channel", stub_chan)

    attempts = 0
    delivered: list[tuple[str, str]] = []

    def flaky_transport(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        _ = reply_markup
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SendError("Telegram tạm thời từ chối (HTTP 429).", retryable=True)
        delivered.append((chat_id, text))
        return {"message_id": attempts}

    messenger = ChatMessenger(gw, transport=flaky_transport, audit_path=audit_path)
    chat_sender = messenger.as_chat_sender()

    # Mô phỏng vòng retry của ReportWorkflow._send_with_retry bắt đúng StubSchedulerSendError
    for attempt in range(2):
        try:
            chat_sender(sender, "emp_004", "Báo cáo tuần UC-06")
            break
        except StubSchedulerSendError as exc:
            if not exc.retryable or attempt == 1:
                raise
    assert attempts == 2
    assert delivered == [("1004", "Báo cáo tuần UC-06")]

    # Lỗi không retryable (người nhận không hợp lệ) phải thoát ngay với retryable=False
    with pytest.raises(StubSchedulerSendError) as exc_perm:
        chat_sender(sender, "emp_005", "Không gửi được")
    assert exc_perm.value.retryable is False


def test_notify_send_error_matches_scheduler_channel_and_wires_report_workflow(
    messenger_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SendError is SchedulerSendError
    assert issubclass(RateLimitError, SchedulerSendError)
    assert issubclass(RecipientDeniedError, SchedulerSendError)

    messenger: ChatMessenger = messenger_env["messenger"]
    sent: list[dict[str, Any]] = messenger_env["sent"]
    sender: Identity = messenger_env["sender_identity"]
    tmp_path: Path = messenger_env["tmp_path"]
    db_dir: Path = messenger_env["db_dir"]

    captured: dict[str, Any] = {}

    class StubReportWorkflow:
        def __init__(
            self,
            data_dir: Path | str = "var",
            *,
            sender: Any,
            db_dir: Path | str | None = None,
            **kwargs: Any,
        ) -> None:
            captured["data_dir"] = data_dir
            captured["sender"] = sender
            captured["db_dir"] = db_dir
            captured["kwargs"] = kwargs

    stub_report_mod = ModuleType("opsagent.graph.report")
    stub_report_mod.ReportWorkflow = StubReportWorkflow  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "opsagent.graph.report", stub_report_mod)

    var_dir = tmp_path / "var"
    wf = create_uc06_report_workflow(messenger, data_dir=var_dir, db_dir=db_dir, extra_flag=True)
    assert isinstance(wf, StubReportWorkflow)
    assert captured["data_dir"] == var_dir
    assert captured["db_dir"] == db_dir
    assert captured["kwargs"] == {"extra_flag": True}

    captured["sender"](sender, "emp_004", "Báo cáo tuần qua create_uc06_report_workflow")
    assert sent[-1]["chat_id"] == "1004"
    assert sent[-1]["text"] == "Báo cáo tuần qua create_uc06_report_workflow"


def test_create_uc06_report_workflow_real_end_to_end(messenger_env: dict[str, Any]) -> None:
    pytest.importorskip("apscheduler")
    from opsagent.scheduler import cron
    from opsagent.scheduler.directory import Directory
    from opsagent.scheduler.metrics import SqliteSources

    gw: TelegramGateway = messenger_env["gw"]
    audit_path: Path = messenger_env["audit_path"]
    sender: Identity = messenger_env["sender_identity"]
    tmp_path: Path = messenger_env["tmp_path"]
    db_dir: Path = messenger_env["db_dir"]

    attempts = 0
    delivered: list[tuple[str, str]] = []

    def flaky_transport(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        _ = reply_markup
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SendError("HTTP 429", retryable=True)
        delivered.append((chat_id, text))
        return {"message_id": 2}

    messenger = ChatMessenger(gw, transport=flaky_transport, audit_path=audit_path)
    scheduled_for = datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)
    now = scheduled_for + timedelta(seconds=5)

    wf = create_uc06_report_workflow(
        messenger,
        data_dir=tmp_path / "uc06_var",
        db_dir=db_dir,
        collect=SqliteSources(db_dir).collect,
        directory=Directory.load(),
        clock=lambda: now,
        audit_path=audit_path,
        trace_root=tmp_path / "traces",
    )
    try:
        job = ScheduledJob(
            job_id="job_tg01",
            owner=sender,
            cron="0 8 * * 1",
            recipients=["emp_004"],
            metrics=["revenue_by_branch"],
            channel="telegram",
            status="active",
        )
        assert wf.jobs.add_checked(job, 99, now) is True
        outcome = wf.trigger("job_tg01", "2026-W45", scheduled_for)
    finally:
        wf.close()

    assert outcome.status == "sent"
    assert attempts == 2
    assert len(delivered) == 1
    assert delivered[0][0] == "1004"
    assert "Báo cáo định kỳ kỳ 2026-W45" in delivered[0][1]
    assert audit.verify(path=audit_path).ok is True
