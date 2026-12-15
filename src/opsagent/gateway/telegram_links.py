"""Mã dùng một lần để nhân viên liên kết Telegram với hồ sơ công ty."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from opsagent.gateway.telegram import TelegramGateway
from opsagent.policy import audit

log = logging.getLogger(__name__)

LINK_TTL = 600
LINK_PREFIX = "link_"


class LinkError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class TelegramLinks:
    def __init__(self, gateway: TelegramGateway, db_path: Path):
        self.gateway = gateway
        self.db_path = db_path

    @contextmanager
    def _write(self):
        if not self.db_path.is_file():
            raise LinkError("Cơ sở dữ liệu nhân sự chưa sẵn sàng.", 503)
        try:
            with closing(sqlite3.connect(self.db_path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS telegram_link_codes (
                    employee_id TEXT PRIMARY KEY,
                    code_hash TEXT NOT NULL UNIQUE,
                    expires_at INTEGER NOT NULL
                )""")
                yield db
        except sqlite3.Error as exc:
            raise LinkError("Tạm thời chưa thể cập nhật liên kết Telegram.", 503) from exc

    def status(self, user_id: str) -> bool:
        return self.gateway.telegram_id_for_user(user_id) is not None

    @staticmethod
    def _verified_employee(db, identity: dict, name: str):
        record = db.execute(
            "SELECT name,role,department,branch,status,telegram_id FROM employees WHERE employee_id=?",
            (identity["user_id"],),
        ).fetchone()
        if (
            not record
            or record["status"] != "active"
            or record["name"] != name
            or any(record[key] != identity[key] for key in ("role", "department", "branch"))
        ):
            raise LinkError("Hồ sơ Web chưa khớp với hồ sơ đang hoạt động trong danh bạ công ty.", 403)
        return record

    def unlink(self, identity: dict, name: str) -> None:
        employee_id = identity["user_id"]
        with self._write() as db:
            self._verified_employee(db, identity, name)
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_unlinked_employees (
                employee_id TEXT PRIMARY KEY
            )""")
            db.execute("INSERT OR IGNORE INTO telegram_unlinked_employees VALUES (?)", (employee_id,))
            db.execute("UPDATE employees SET telegram_id=NULL WHERE employee_id=?", (employee_id,))
            db.execute("DELETE FROM telegram_link_codes WHERE employee_id=?", (employee_id,))
        self._audit_link(employee_id, "unlink_telegram")

    def issue(self, identity: dict, name: str) -> str:
        employee_id = identity["user_id"]
        code = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._write() as db:
            record = self._verified_employee(db, identity, name)
            if record["telegram_id"] or self.status(employee_id):
                raise LinkError("Hồ sơ này đã liên kết Telegram.")
            db.execute("DELETE FROM telegram_link_codes WHERE expires_at <= ?", (now,))
            db.execute(
                """INSERT INTO telegram_link_codes VALUES (?,?,?)
                   ON CONFLICT(employee_id) DO UPDATE SET
                       code_hash=excluded.code_hash, expires_at=excluded.expires_at""",
                (employee_id, hashlib.sha256(code.encode()).hexdigest(), now + LINK_TTL),
            )
        return LINK_PREFIX + code

    def redeem(self, payload: str, telegram_id: int | str) -> str:
        tg_id = str(telegram_id)
        if not re.fullmatch(r"link_[A-Za-z0-9_-]{43}", payload) or not re.fullmatch(r"[1-9][0-9]{0,19}", tg_id):
            raise LinkError("Liên kết Telegram không hợp lệ.")
        code_hash = hashlib.sha256(payload.removeprefix(LINK_PREFIX).encode()).hexdigest()
        with self._write() as db:
            record = db.execute(
                """SELECT e.employee_id, e.status, e.telegram_id, c.expires_at
                   FROM telegram_link_codes c JOIN employees e USING(employee_id) WHERE c.code_hash=?""",
                (code_hash,),
            ).fetchone()
            if not record or record["expires_at"] <= int(time.time()) or record["status"] != "active":
                raise LinkError("Liên kết đã hết hạn hoặc đã dùng. Hãy tạo liên kết mới trên Web.")
            employee_id = record["employee_id"]
            if record["telegram_id"] or self.status(employee_id):
                raise LinkError("Hồ sơ này đã liên kết Telegram.")
            if self.gateway.find_telegram_employee(tg_id) is not None:
                raise LinkError("Tài khoản Telegram này đã liên kết với một hồ sơ.")
            db.execute("UPDATE employees SET telegram_id=? WHERE employee_id=?", (tg_id, employee_id))
            db.execute("DELETE FROM telegram_link_codes WHERE employee_id=?", (employee_id,))
        self._audit_link(employee_id, "link_telegram")
        return employee_id

    def _audit_link(self, employee_id: str, action: str) -> None:
        try:
            audit.append(
                run_id=f"telegram-link-{uuid4().hex}",
                user_id=employee_id,
                agent="gateway",
                tool="gateway:telegram",
                resource="gateway.identity",
                action=action,
                decision="allow",
                via="manual",
                path=self.gateway.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            log.error("Không ghi được audit %s cho %s.", action, employee_id)
