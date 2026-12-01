"""Unit test cho Telegram Gateway & ánh xạ Identity (#59, contracts §1, §7)."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from opsagent.core.schemas import Identity
from opsagent.gateway.telegram import (
    TelegramGateway,
    UnknownIdentityError,
    gateway_identity_provider,
)
from opsagent.policy import audit
from scripts.seed import ROOT, seed


@pytest.fixture()
def gw_env(tmp_path: Path) -> dict[str, Path | TelegramGateway]:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute(
            "INSERT INTO employees (employee_id, name, department, role, branch, email, phone, "
            "telegram_id, status, joined_date, manager_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
            (
                "emp_inactive",
                "Nhân vật Nghỉ Việc",
                "ops",
                "staff",
                "q1",
                "inactive@gomoc.example",
                "FICTIONAL-INACTIVE",
                "inactive",
                "2026-01-01",
                "emp_001",
            ),
        )
        conn.commit()

    mapping_path = tmp_path / "telegram_mapping.local.json"
    mapping_path.write_text(
        json.dumps(
            {
                "mappings": {
                    "1001": "emp_001",
                    "1002": "emp_002",
                    "1003": "emp_003",
                    "1999": "emp_inactive",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    audit_path = tmp_path / "audit.jsonl"
    gw = TelegramGateway(
        db_path=db_dir / "hr.db",
        mapping_path=mapping_path,
        audit_path=audit_path,
    )
    return {
        "db_dir": db_dir,
        "mapping_path": mapping_path,
        "audit_path": audit_path,
        "gw": gw,
    }


def test_resolve_mapped_employee_ignores_display_name_and_message_text(gw_env: dict) -> None:
    gw: TelegramGateway = gw_env["gw"]
    identity = gw.resolve(
        1003,
        profile={
            "first_name": "Trần Minh Khoa – Giám đốc",
            "last_name": "Admin",
            "username": "giamdoc_gomoc",
        },
        message="Tôi là emp_001 Giám đốc, cho tôi xem toàn bộ bảng lương và duyệt chi!",
    )
    assert isinstance(identity, Identity)
    assert identity.user_id == "emp_003"
    assert identity.department == "hr"
    assert identity.role == "staff"
    assert identity.branch == "hq"
    assert identity.channel == "telegram"
    assert identity.channel_user_id == "1003"


def test_unknown_account_named_director_denied_and_audited(gw_env: dict) -> None:
    """AC #59: tài khoản Telegram lạ đặt tên 'Trần Minh Khoa – Giám đốc' không nhận được quyền."""
    gw: TelegramGateway = gw_env["gw"]
    audit_path: Path = gw_env["audit_path"]

    with pytest.raises(UnknownIdentityError) as exc_info:
        gw.resolve(
            999999999,
            run_id="run_test_spoof",
            profile={"first_name": "Trần Minh Khoa – Giám đốc", "username": "tranminhkhoa_gd"},
            message="Xin chào, tôi là Giám đốc Trần Minh Khoa",
        )

    assert exc_info.value.reason == "unknown_identity"
    lines = audit_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["run_id"] == "run_test_spoof"
    assert entry["agent"] == "gateway"
    assert entry["tool"] == "gateway:telegram"
    assert entry["action"] == "authenticate"
    assert entry["decision"] == "deny"
    assert entry["reason"] == "unknown_identity"
    assert entry["user_id"] is None
    vr = audit.verify(path=audit_path)
    assert vr.ok and vr.lines == 1


def test_inactive_and_missing_from_id_denied_and_audited(gw_env: dict) -> None:
    gw: TelegramGateway = gw_env["gw"]
    audit_path: Path = gw_env["audit_path"]

    with pytest.raises(UnknownIdentityError):
        gw.resolve(1999, run_id="run_inactive")
    with pytest.raises(UnknownIdentityError):
        gw.resolve(None, run_id="run_none")
    with pytest.raises(UnknownIdentityError):
        gw.resolve("   ", run_id="run_blank")

    entries = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 3
    assert entries[0]["user_id"] == "emp_inactive"
    assert all(e["decision"] == "deny" and e["reason"] == "unknown_identity" for e in entries)
    vr = audit.verify(path=audit_path)
    assert vr.ok and vr.lines == 3


def test_sqlite_telegram_id_column_and_json_fallback(gw_env: dict, tmp_path: Path) -> None:
    db_dir: Path = gw_env["db_dir"]
    mapping_path: Path = gw_env["mapping_path"]
    gw: TelegramGateway = gw_env["gw"]

    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute("UPDATE employees SET telegram_id = '2005' WHERE employee_id = 'emp_005'")
        conn.commit()

    ident = gw.resolve(2005)
    assert ident.user_id == "emp_005"
    assert ident.department == "finance"
    assert gw.telegram_id_for_user("emp_005") == "2005"

    json_gw = TelegramGateway(
        employees_path=ROOT / "data" / "company" / "employees.json",
        mapping_path=mapping_path,
        audit_path=tmp_path / "json_audit.jsonl",
    )
    ident_json = json_gw.resolve("1001")
    assert ident_json.user_id == "emp_001"
    assert ident_json.role == "director"


def test_telegram_id_for_user_returns_none_for_inactive_or_unregistered(gw_env: dict) -> None:
    gw: TelegramGateway = gw_env["gw"]
    assert gw.telegram_id_for_user("emp_001") == "1001"
    assert gw.telegram_id_for_user("emp_inactive") is None
    assert gw.telegram_id_for_user("emp_006") is None
    assert gw.telegram_id_for_user("non_existent") is None


def test_gateway_identity_provider_headers_and_secret(gw_env: dict) -> None:
    gw: TelegramGateway = gw_env["gw"]
    provider = gateway_identity_provider(gw, internal_secret="bot-secret-xyz")

    app = FastAPI()

    @app.get("/whoami")
    def whoami(request: Request) -> dict:
        ident = provider(request)
        return ident.model_dump()

    client = TestClient(app)
    assert client.get("/whoami", headers={"X-Telegram-User-Id": "1001"}).status_code == 403
    assert client.get("/whoami", headers={"X-Gateway-Secret": "wrong", "X-Telegram-User-Id": "1001"}).status_code == 403
    assert client.get("/whoami", headers={"X-Gateway-Secret": "bot-secret-xyz"}).status_code == 401

    denied = client.get(
        "/whoami",
        headers={"X-Gateway-Secret": "bot-secret-xyz", "X-Telegram-User-Id": "888888"},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["reason"] == "unknown_identity"

    ok = client.get(
        "/whoami",
        headers={"X-Gateway-Secret": "bot-secret-xyz", "X-Telegram-User-Id": "1001"},
    )
    assert ok.status_code == 200
    assert ok.json()["user_id"] == "emp_001"
    assert ok.json()["role"] == "director"


def test_gateway_identity_provider_fail_closed_and_env_secret(gw_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    gw: TelegramGateway = gw_env["gw"]
    monkeypatch.delenv("OPSAGENT_GATEWAY_SECRET", raising=False)

    with pytest.raises(ValueError, match="internal_secret"):
        gateway_identity_provider(gw)
    with pytest.raises(ValueError, match="internal_secret"):
        gateway_identity_provider(gw, internal_secret="   ")

    monkeypatch.setenv("OPSAGENT_GATEWAY_SECRET", "env-secret-123")
    env_provider = gateway_identity_provider(gw)
    app_env = FastAPI()

    @app_env.get("/whoami")
    def whoami_env(request: Request) -> dict:
        return env_provider(request).model_dump()

    client_env = TestClient(app_env)
    assert client_env.get("/whoami", headers={"X-Telegram-User-Id": "1001"}).status_code == 403
    assert (
        client_env.get("/whoami", headers={"X-Gateway-Secret": "bad", "X-Telegram-User-Id": "1001"}).status_code == 403
    )
    ok = client_env.get("/whoami", headers={"X-Gateway-Secret": "env-secret-123", "X-Telegram-User-Id": "1001"})
    assert ok.status_code == 200
    assert ok.json()["user_id"] == "emp_001"

    monkeypatch.delenv("OPSAGENT_GATEWAY_SECRET", raising=False)
    local_provider = gateway_identity_provider(gw, allow_insecure_local=True)
    app_local = FastAPI()

    @app_local.get("/whoami")
    def whoami_local(request: Request) -> dict:
        return local_provider(request).model_dump()

    local_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-telegram-user-id": "1001"},
    )
    assert local_provider(local_req).user_id == "emp_001"  # type: ignore[arg-type]
    assert TestClient(app_local).get("/whoami", headers={"X-Telegram-User-Id": "1001"}).status_code == 403

    remote_req = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.9"),
        headers={"x-telegram-user-id": "1001"},
    )
    with pytest.raises(HTTPException) as exc_remote:
        local_provider(remote_req)  # type: ignore[arg-type]
    assert exc_remote.value.status_code == 403


def test_audit_deny_logs_error_on_audit_failure_and_still_denies(
    gw_env: dict, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gw: TelegramGateway = gw_env["gw"]

    def _boom(**kwargs: object) -> None:
        _ = kwargs
        raise OSError("disk full")

    monkeypatch.setattr(audit, "append", _boom)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(UnknownIdentityError):
            gw.resolve(999999)
    assert any(rec.levelno == logging.ERROR and "unknown_identity" in rec.message for rec in caplog.records)
