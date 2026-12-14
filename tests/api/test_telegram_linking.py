"""Kiểm thử cấp mã trên Web và đổi mã qua Bot Telegram."""

import asyncio
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.gateway.telegram import TelegramGateway, UnknownIdentityError
from opsagent.gateway.telegram_links import LinkError, TelegramLinks
from scripts.seed import seed


def test_telegram_link_web_and_bot(tmp_path, monkeypatch):
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.setenv("OPSAGENT_TELEGRAM_MAPPING", str(tmp_path / "mapping.json"))
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "gomoc_test_bot")
    company = tmp_path / "company"
    seed(output=company)
    db_path = company / "hr.db"
    gateway = TelegramGateway(db_path=db_path)
    links = TelegramLinks(gateway, db_path)
    app = create_app(tmp_path / "workflow", db_dir=company, schedule_factory=lambda _: None, enable_scheduler=False)
    endpoint = "/api/me/telegram"

    with TestClient(app) as client:
        assert client.post(endpoint + "/link").status_code == 401
        login = client.post("/api/login", json={"code": "nhanvien-012"})
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        assert client.post(endpoint + "/link").status_code == 403
        assert client.post(endpoint + "/link", headers=csrf | {"X-Forwarded-For": "203.0.113.5"}).status_code == 403

        def issue():
            result = client.post(endpoint + "/link", headers=csrf)
            assert result.status_code == 200, result.text
            assert result.headers["Cache-Control"] == "no-store"
            return result.json()["url"].split("?start=")[1]

        def expect_rejected(payload, telegram_id=971000001):
            with pytest.raises(LinkError):
                links.redeem(payload, telegram_id)

        expired = issue()
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE telegram_link_codes SET expires_at=0 WHERE employee_id='emp_012'")
        expect_rejected(expired)
        replaced = issue()
        valid = issue()
        expect_rejected(replaced)

        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("UPDATE employees SET telegram_id='971000002' WHERE employee_id='emp_011'")
        expect_rejected(valid, 971000002)
        assert client.get(endpoint).json() == {"linked": False, "available": True}

        handlers = TelegramBotHandlers(gateway, api=None)
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_message=SimpleNamespace(text="/start " + valid, reply_text=reply),
            effective_chat=SimpleNamespace(type="group"),
            effective_user=SimpleNamespace(id=971000001),
        )
        context = SimpleNamespace(args=[valid])
        asyncio.run(handlers.start_command(update, context))
        assert client.get(endpoint).json()["linked"] is False

        update.effective_chat.type = "private"
        asyncio.run(handlers.start_command(update, context))
        assert "Đã liên kết" in reply.call_args.args[0]
        assert client.get(endpoint).json()["linked"] is True
        assert gateway.resolve(971000001).user_id == "emp_012"
        assert gateway.resolve(971000001).role == "staff"
        assert client.post(endpoint + "/link", headers=csrf).status_code == 409
        expect_rejected(valid, 971000003)

        mapping = tmp_path / "mapping.json"
        mapping.write_text('{"mappings":{"971000001":"emp_012","971000015":"emp_015"}}', encoding="utf-8")
        assert client.delete(endpoint).status_code == 403
        assert client.delete(endpoint, headers=csrf | {"X-Forwarded-For": "203.0.113.5"}).status_code == 403
        assert client.delete(endpoint, headers=csrf).json() == {"linked": False}
        assert client.get(endpoint).json()["linked"] is False
        with pytest.raises(UnknownIdentityError):
            gateway.resolve(971000001)

        login = client.post("/api/login", json={"code": "nhanvien-015"})
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        assert client.get(endpoint).json()["linked"] is True
        assert client.delete(endpoint, headers=csrf).status_code == 200
        with pytest.raises(UnknownIdentityError):
            gateway.resolve(971000015)
        assert "971000015" in mapping.read_text(encoding="utf-8")

        login = client.post("/api/login", json={"code": "nhanvien-014"})
        csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
        new_link = issue()
        assert links.redeem(new_link, 971000001) == "emp_014"
        assert gateway.resolve(971000001).user_id == "emp_014"
