"""Gateway Telegram và ánh xạ `from.id` -> `Identity` (UC-09 #59, contracts §1).

Nguyên tắc an toàn:
- Danh tính (`user_id`, `department`, `role`, `branch`) chỉ lấy từ bảng `employees` (SQLite `hr.db`
  hoặc `data/company/employees.json`) và ánh xạ cục bộ `from.id -> employee_id`.
- Tuyệt đối không đọc tên hiển thị Telegram (`first_name`, `last_name`, `username`) hay nội dung
  tin nhắn để suy ra chức vụ hoặc quyền hạn.
- `from.id` lạ, nhân viên đã nghỉ (`status != 'active'`), hoặc thiếu danh tính đều bị từ chối
  và ghi audit `decision='deny'`, `reason='unknown_identity'`.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from pydantic import ValidationError

from opsagent.core.schemas import Identity
from opsagent.policy import audit

log = logging.getLogger(__name__)
_LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "testclient"})
ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MAPPING_PATH = ROOT / "data" / "company" / "telegram_mapping.local.json"
DEFAULT_EMPLOYEES_PATH = ROOT / "data" / "company" / "employees.json"


class UnknownIdentityError(PermissionError):
    """Tài khoản Telegram chưa liên kết hoặc nhân viên không còn hoạt động (`unknown_identity`)."""

    def __init__(
        self,
        message: str = (
            "Tài khoản Telegram của bạn chưa được liên kết với nhân viên đang hoạt động trong hệ thống "
            "(mã lý do: unknown_identity)."
        ),
        *,
        run_id: str = "",
        channel_user_id: str = "",
        reason: str = "unknown_identity",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.run_id = run_id
        self.channel_user_id = channel_user_id
        self.reason = reason


def _default_db_path() -> Path:
    return Path(os.getenv("DB_DIR", ROOT / "var")) / "hr.db"


def _default_mapping_path() -> Path:
    env = os.getenv("OPSAGENT_TELEGRAM_MAPPING")
    return Path(env) if env else DEFAULT_MAPPING_PATH


class TelegramGateway:
    """Ánh xạ Telegram `from.id` sang `Identity` đã xác thực và ghi audit khi bị từ chối."""

    def __init__(
        self,
        *,
        db_path: Path | str | None = None,
        employees_path: Path | str | None = None,
        mapping_path: Path | str | None = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self._explicit_db = db_path is not None
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self._explicit_employees = employees_path is not None
        self.employees_path = Path(employees_path) if employees_path is not None else DEFAULT_EMPLOYEES_PATH
        self._explicit_mapping = mapping_path is not None
        self.mapping_path = Path(mapping_path) if mapping_path is not None else _default_mapping_path()
        self.audit_path = Path(audit_path) if audit_path is not None else None

    def _load_mappings(self) -> dict[str, str]:
        path = self.mapping_path if self._explicit_mapping else _default_mapping_path()
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return {}
        entries = raw.get("mappings") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {str(k).strip(): str(v).strip() for k, v in entries.items() if str(k).strip() and str(v).strip()}

    def _use_sqlite(self) -> bool:
        if self._explicit_employees and not self._explicit_db:
            return False
        db = self.db_path if self._explicit_db else _default_db_path()
        if not db.is_file():
            return False
        try:
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='employees'").fetchone()
                return row is not None
        except sqlite3.Error:
            return False

    def _query_db_employee(
        self, *, telegram_id: str | None = None, employee_id: str | None = None, legacy_mapping: bool = False
    ) -> dict | None:
        db = self.db_path if self._explicit_db else _default_db_path()
        try:
            with closing(sqlite3.connect(db)) as conn:
                conn.row_factory = sqlite3.Row
                if telegram_id is not None:
                    row = conn.execute(
                        "SELECT employee_id, name, department, role, branch, status, telegram_id "
                        "FROM employees WHERE telegram_id = ?",
                        (telegram_id,),
                    ).fetchone()
                elif employee_id is not None:
                    if (
                        legacy_mapping
                        and conn.execute(
                            """SELECT 1 FROM sqlite_master WHERE type='table' AND name='telegram_unlinked_employees'"""
                        ).fetchone()
                        and conn.execute(
                            "SELECT 1 FROM telegram_unlinked_employees WHERE employee_id=?", (employee_id,)
                        ).fetchone()
                    ):
                        return None
                    row = conn.execute(
                        "SELECT employee_id, name, department, role, branch, status, telegram_id "
                        "FROM employees WHERE employee_id = ?",
                        (employee_id,),
                    ).fetchone()
                else:
                    return None
                return dict(row) if row is not None else None
        except sqlite3.Error:
            return None

    def _load_json_employees(self) -> list[dict[str, Any]]:
        if not self.employees_path.is_file():
            return []
        try:
            rows = json.loads(self.employees_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return []
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def get_employee(self, employee_id: str) -> dict[str, Any] | None:
        """Lấy thông tin nhân viên nội bộ từ SQLite `hr.db` hoặc `employees.json`."""
        uid = str(employee_id or "").strip()
        if not uid:
            return None
        if self._use_sqlite():
            return self._query_db_employee(employee_id=uid)
        for row in self._load_json_employees():
            if row.get("employee_id") == uid:
                return row
        return None

    def is_active_employee(self, employee_id: str) -> bool:
        emp = self.get_employee(employee_id)
        return emp is not None and emp.get("status") == "active"

    def find_telegram_employee(self, tg_id: str) -> dict[str, Any] | None:
        mappings = self._load_mappings()
        mapped_id = mappings.get(tg_id)
        if self._use_sqlite():
            emp = self._query_db_employee(telegram_id=tg_id)
            if emp is None and mapped_id:
                mapped = self._query_db_employee(employee_id=mapped_id, legacy_mapping=True)
                if mapped and not mapped.get("telegram_id"):
                    return mapped
            return emp
        rows = self._load_json_employees()
        for row in rows:
            if row.get("telegram_id") is not None and str(row.get("telegram_id")).strip() == tg_id:
                return row
        if mapped_id:
            for row in rows:
                if row.get("employee_id") == mapped_id:
                    return row
        return None

    def telegram_id_for_user(self, user_id: str) -> str | None:
        """Tra cứu `chat_id` Telegram của nhân viên nội bộ đang hoạt động và xác minh tra ngược khớp danh tính."""
        emp = self.get_employee(user_id)
        if emp is None or emp.get("status") != "active":
            return None
        emp_id = emp["employee_id"]

        def _matches_owner(tg_id: str) -> bool:
            owner = self.find_telegram_employee(tg_id)
            return owner is not None and owner.get("employee_id") == emp_id and owner.get("status") == "active"

        direct_tg = emp.get("telegram_id")
        if direct_tg is not None and str(direct_tg).strip():
            candidate = str(direct_tg).strip()
            if _matches_owner(candidate):
                return candidate
        mappings = self._load_mappings()
        for tg_id, mapped_emp_id in mappings.items():
            if mapped_emp_id == emp_id and _matches_owner(tg_id):
                return tg_id
        return None

    def _audit_deny(self, *, run_id: str, user_id: str | None) -> None:
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent="gateway",
                tool="gateway:telegram",
                resource="gateway.identity",
                action="authenticate",
                decision="deny",
                reason="unknown_identity",
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError) as exc:
            # Fail closed: vẫn từ chối kể cả khi audit log gặp sự cố, nhưng ghi log cho vận hành.
            log.error(
                "Không ghi được audit log cho unknown_identity (run_id=%s, user_id=%s): %s",
                run_id,
                user_id,
                exc,
            )

    def resolve(
        self,
        from_user_id: int | str | None,
        *,
        run_id: str | None = None,
        profile: dict[str, Any] | None = None,
        message: str | None = None,
    ) -> Identity:
        """Ánh xạ `from.id` sang `Identity` (contracts §1).

        Tham số `profile` (tên hiển thị, username) và `message` bị bỏ qua hoàn toàn để
        chống giả mạo danh tính qua tên tài khoản hoặc nội dung tin nhắn.
        """
        _ = (profile, message)
        rid = run_id or f"run_{uuid.uuid4().hex[:16]}"
        tg_id = "" if from_user_id is None else str(from_user_id).strip()
        if not tg_id:
            self._audit_deny(run_id=rid, user_id=None)
            raise UnknownIdentityError(run_id=rid, channel_user_id="")

        emp = self.find_telegram_employee(tg_id)
        if emp is None or emp.get("status") != "active":
            self._audit_deny(run_id=rid, user_id=emp.get("employee_id") if emp else None)
            raise UnknownIdentityError(run_id=rid, channel_user_id=tg_id)

        try:
            return Identity(
                user_id=emp["employee_id"],
                department=emp["department"],
                role=emp["role"],
                branch=emp["branch"],
                channel="telegram",
                channel_user_id=tg_id,
            )
        except (KeyError, ValidationError) as exc:
            self._audit_deny(run_id=rid, user_id=emp.get("employee_id"))
            raise UnknownIdentityError(run_id=rid, channel_user_id=tg_id) from exc


def gateway_identity_provider(
    gateway: TelegramGateway,
    *,
    internal_secret: str | None = None,
    allow_insecure_local: bool = False,
):
    """Tạo `IdentityProvider` cho FastAPI (`runs_app`) để xác thực request từ adapter Telegram (fail-closed)."""
    import secrets

    secret = (
        (os.getenv("OPSAGENT_GATEWAY_SECRET") or "").strip() if internal_secret is None else internal_secret.strip()
    )
    if not secret and not allow_insecure_local:
        raise ValueError(
            "Thiếu internal_secret (hoặc OPSAGENT_GATEWAY_SECRET) cho gateway_identity_provider (fail-closed)."
        )

    def _provider(request: Request) -> Identity:
        if secret:
            supplied = request.headers.get("x-gateway-secret", "")
            if not supplied or not secrets.compare_digest(supplied, secret):
                raise HTTPException(status_code=403, detail="Không hợp lệ xác thực gateway nội bộ.")
        else:
            if request.client is None or request.client.host not in _LOCAL_CLIENTS:
                raise HTTPException(
                    status_code=403,
                    detail="Chế độ dev không có secret chỉ nhận request từ máy local.",
                )
        tg_id = request.headers.get("x-telegram-user-id", "").strip()
        if not tg_id:
            raise HTTPException(status_code=401, detail="Thiếu header X-Telegram-User-Id từ gateway.")
        try:
            return gateway.resolve(tg_id)
        except UnknownIdentityError as exc:
            raise HTTPException(
                status_code=403,
                detail={"code": "policy_denied", "reason": exc.reason, "message": exc.message},
            ) from exc

    return _provider
