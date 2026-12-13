"""Quản lý hồ sơ và tài khoản web của nhân viên demo."""

import hashlib
import json
import secrets
from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from opsagent.hr.repository import HRRepository, canonical
from opsagent.hr.schemas import HRFailure
from opsagent.policy import audit

_APPROVAL_REFERENCES = ("approvals", ("requested_by", "approver_user_id"), "phiếu phê duyệt")
_EMPLOYEE_REFERENCES = {
    "main": (
        ("attendance", ("employee_id",), "chấm công"),
        ("shifts", ("employee_id",), "ca làm"),
        ("employee_requests", ("requested_by", "approver_user_id"), "đơn nhân sự"),
        ("leave_updates", ("employee_id",), "lịch sử nghỉ phép"),
        _APPROVAL_REFERENCES,
    ),
    "company": (
        ("departments", ("manager_id",), "phòng ban phụ trách"),
        ("attendance", ("employee_id",), "chấm công"),
        ("shifts", ("employee_id",), "ca làm"),
        ("leave_requests", ("employee_id",), "đơn nghỉ phép"),
        ("payroll", ("employee_id",), "bảng lương"),
    ),
    "inventory": (
        (
            "stock_requests",
            ("created_by", "warehouse_user_id", "driver_user_id", "received_by", "reset_by"),
            "phiếu chuyển hàng",
        ),
        ("stock_transfer_events", ("user_id",), "lịch sử chuyển hàng"),
        ("receipts", ("received_by",), "phiếu nhập hàng"),
    ),
    "ledger": (
        ("payment_requests", ("created_by",), "đề nghị thanh toán"),
        ("receipts", ("received_by",), "phiếu nhập hàng"),
    ),
    "approvals": (_APPROVAL_REFERENCES,),
    "schedule_approvals": (_APPROVAL_REFERENCES,),
    "scheduler": (
        ("scheduled_jobs", ("owner_id",), "lịch báo cáo"),
        ("confirmations", ("owner_id",), "xác nhận lịch báo cáo"),
        ("job_deliveries", ("user_id",), "lịch sử gửi báo cáo"),
        ("report_inbox", ("user_id",), "báo cáo đã nhận"),
    ),
}


class EmployeeForm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=80)
    department: str
    role: str
    branch: str
    joined_date: date
    manager_id: str | None = Field(default=None, max_length=64)
    username: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9._-]*$")
    password: SecretStr | None = None


def _password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64 * 1024**2).hex()


def matches_password(account, password):
    return password is not None and secrets.compare_digest(
        account["password_hash"], _password_hash(password, account["salt"])
    )


class EmployeeDirectory:
    def __init__(self, work_db, company_db, fixture_dir, fixtures, demo_codes):
        self.repo = HRRepository(work_db, fixture_dir)
        self.company_db = Path(company_db)
        self.fixtures = fixtures
        self.demo_codes = demo_codes
        self.codes_by_employee = {employee_id: code for code, employee_id in demo_codes.items()}

    def _attach_company(self, db):
        if self.company_db.is_file() and self.company_db.resolve() != self.repo.db_path.resolve():
            db.execute("ATTACH DATABASE ? AS company", (str(self.company_db),))
            return db.execute("SELECT 1 FROM company.sqlite_master WHERE name='employees'").fetchone() is not None
        return False

    def _employees(self, db, company):
        employees = dict(self.fixtures)
        if company:
            employees.update({r["employee_id"]: dict(r) for r in db.execute("SELECT * FROM company.employees")})
        employees.update(
            {r["employee_id"]: json.loads(r["payload"]) for r in db.execute("SELECT * FROM main.employees")}
        )
        return employees

    def _accounts(self, db):
        return {r["employee_id"]: dict(r) for r in db.execute("SELECT * FROM web_employee_accounts")}

    def snapshot(self):
        if not self.repo.db_path.is_file():
            return self.fixtures, {}
        with self.repo.connect() as db:
            db.execute("BEGIN")
            return self._employees(db, self._attach_company(db)), self._accounts(db)

    def seed(self):
        self.repo.seed()
        with self.repo.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS web_employee_accounts (
                employee_id TEXT PRIMARY KEY REFERENCES employees(employee_id),
                username TEXT NOT NULL UNIQUE,
                salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                revision INTEGER NOT NULL)""")

    def login_entries(self, employees, accounts):
        entries = {code: employee_id for code, employee_id in self.demo_codes.items() if employee_id not in accounts}
        entries.update({a["username"]: employee_id for employee_id, a in accounts.items()})
        return {
            code: employee_id
            for code, employee_id in entries.items()
            if employees.get(employee_id, {}).get("status") == "active"
        }

    def _identity(self, current, employees, accounts):
        identity = current["identity"]
        employee_id = identity["user_id"]
        employee = employees.get(employee_id, {})
        revision = accounts.get(employee_id, {}).get("revision", 0)
        if (
            employee.get("status") != "active"
            or current.get("credential_revision", 0) != revision
            or any(identity[key] != employee.get(key) for key in ("role", "department", "branch"))
        ):
            raise HTTPException(401, "Phiên đăng nhập đã hết hiệu lực. Vui lòng đăng nhập lại.")
        return identity

    def validate_session(self, current):
        self._identity(current, *self.snapshot())

    @staticmethod
    def _require_manager(identity):
        if not HRRepository.hr_admin(identity):
            raise HTTPException(403, "Chỉ quản lý nhân sự và giám đốc được quản lý nhân viên.")

    def list(self, current):
        employees, accounts = self.snapshot()
        identity = self._identity(current, employees, accounts)
        self._require_manager(identity)
        result = []
        for employee_id, employee in sorted(employees.items()):
            if employee["status"] != "active" or employee["role"] == "admin":
                continue
            result.append(
                {
                    key: employee.get(key)
                    for key in ("employee_id", "name", "department", "role", "branch", "joined_date")
                }
                | {
                    "username": accounts.get(employee_id, {}).get("username", self.codes_by_employee.get(employee_id)),
                    "manager_id": employee.get("manager_id"),
                    "editable": employee["role"] != "director" or identity["role"] == "director",
                    "removable": employee_id != identity["user_id"] and employee["role"] != "director",
                }
            )
        return result

    def _attach_dependencies(self, db, schedule_dir):
        company_dir = self.company_db.parent
        paths = {
            "inventory": company_dir / "inventory.db",
            "ledger": company_dir / "ledger.db",
            "approvals": company_dir / "approvals.db",
            "scheduler": schedule_dir / "scheduler.db",
            "schedule_approvals": schedule_dir / "approvals.db",
        }
        attached = {}
        for schema, path in paths.items():
            if not path.is_file():
                continue
            if path.resolve() in attached:
                continue
            db.execute(f"ATTACH DATABASE ? AS {schema}", (str(path),))
            attached[path.resolve()] = schema
        return tuple(attached.values())

    @staticmethod
    def _check_dependencies(db, schemas, employees, employee_id):
        blockers = set()
        if any(e.get("manager_id") == employee_id and e["status"] == "active" for e in employees.values()):
            blockers.add("nhân viên đang quản lý")
        for schema in schemas:
            for table, columns, label in _EMPLOYEE_REFERENCES[schema]:
                # Cơ sở dữ liệu cũ có thể chưa có các cột giao nhận mới.
                existing = {r["name"] for r in db.execute(f"PRAGMA {schema}.table_info({table})")}
                conditions = [f"{column} = ?" for column in columns if column in existing]
                if table in {"scheduled_jobs", "confirmations"} and "body" in existing:
                    path = "$.job.recipients" if table == "confirmations" else "$.recipients"
                    conditions.append(f"EXISTS (SELECT 1 FROM json_each(body, '{path}') WHERE value = ?)")
                if table == "approvals":
                    payload = next((column for column in ("payload", "payload_json") if column in existing), None)
                    if payload:
                        conditions.append(
                            f"EXISTS (SELECT 1 FROM json_tree({payload}) WHERE key = 'employee_id' AND value = ?)"
                        )
                if (
                    conditions
                    and db.execute(
                        f"SELECT 1 FROM {schema}.{table} WHERE {' OR '.join(conditions)} LIMIT 1",
                        (employee_id,) * len(conditions),
                    ).fetchone()
                ):
                    blockers.add(label)
        if blockers:
            raise HTTPException(
                409, "Không thể xóa nhân viên vì còn liên quan đến " + ", ".join(sorted(blockers)) + "."
            )

    def save(self, current, employee_id=None, form=None, *, schedule_dir=None):
        self._require_manager(current["identity"])
        password = form.password.get_secret_value() if form and form.password else None
        if password is not None and not 8 <= len(password) <= 128:
            raise HRFailure("validation_failed", "Mật khẩu cần từ 8 đến 128 ký tự.")
        salt = secrets.token_hex(16) if password else None
        hashed = _password_hash(password, salt) if password else None

        with self.repo.connect() as db:
            company = self._attach_company(db)
            dependencies = ()
            if form is None:
                dependencies = self._attach_dependencies(db, schedule_dir or self.company_db.parent)
            db.execute("BEGIN IMMEDIATE")
            employees = self._employees(db, company)
            accounts = self._accounts(db)
            identity = self._identity(current, employees, accounts)
            self._require_manager(identity)
            target = employees.get(employee_id)
            company_row = (
                company
                and db.execute("SELECT name FROM company.employees WHERE employee_id=?", (employee_id,)).fetchone()
            )
            collision = bool(
                target
                and company_row
                and target.get("created_by")
                and not target.get("web_company_linked")
                and (target.get("web_company_collision") or target["name"] != company_row["name"])
            )
            if employee_id is not None:
                if not target or target["status"] != "active":
                    raise HTTPException(404, "Không tìm thấy nhân viên đang hoạt động.")
                if target["role"] == "admin" or (target["role"] == "director" and identity["role"] != "director"):
                    raise HTTPException(403, "Bạn không có quyền chỉnh sửa tài khoản này.")

            if form is None:
                if employee_id == identity["user_id"] or target["role"] == "director":
                    raise HTTPException(403, "Không thể xóa tài khoản đang dùng hoặc tài khoản giám đốc.")
                schemas = ("main", "company", *dependencies) if company else ("main", *dependencies)
                self._check_dependencies(db, schemas, employees, employee_id)
                record = target | {"status": "inactive"}
            else:
                record, employee_id = self._save_profile(db, identity, employees, employee_id, target, form)
                if collision and (form.username or hashed):
                    raise HTTPException(
                        409, "Mã hồ sơ cũ trùng danh bạ công ty. Cần xử lý mã trùng trước khi cấp tài khoản."
                    )
            if collision:
                record["web_company_collision"] = True
            elif company:
                record["web_company_linked"] = True

            db.execute(
                "INSERT INTO main.employees VALUES (?,?) "
                "ON CONFLICT(employee_id) DO UPDATE SET payload=excluded.payload",
                (employee_id, canonical(record)),
            )
            if form is not None:
                self._save_account(
                    db, accounts.get(employee_id), employee_id, form.username.lower(), salt, hashed, target
                )
            if company and not collision:
                self._sync_company(db, employee_id, record)
                if target is None:
                    db.execute(
                        """INSERT INTO company.leave_balance
                           (employee_id,year,annual_leave_total,annual_leave_remaining)
                           SELECT employee_id,year,annual_days,annual_days FROM main.balances WHERE employee_id=?""",
                        (employee_id,),
                    )
        audit.append(
            run_id=f"employee:{uuid4().hex}",
            user_id=identity["user_id"],
            agent="hr",
            tool="web_employee_directory",
            resource="hr.employee",
            action="delete" if form is None else ("update" if target else "create"),
            decision="allow",
            reason=employee_id,
            via="manual",
        )
        return {"employee_id": employee_id}

    def _save_profile(self, db, identity, employees, employee_id, target, form):
        name = " ".join(form.name.split())
        if len(name) < 2 or form.department not in self.repo.DEPARTMENTS or form.branch not in self.repo.BRANCHES:
            raise HRFailure("validation_failed", "Kiểm tra họ tên, phòng ban và nơi làm việc.")
        if form.role not in self.repo.ROLES and not (target and target["role"] == form.role == "director"):
            raise HRFailure("validation_failed", "Vai trò không hợp lệ.")
        fields = {
            "name": name,
            "department": form.department,
            "role": form.role,
            "branch": form.branch,
            "joined_date": form.joined_date.isoformat(),
        }
        if target and (employee_id == identity["user_id"] or target["role"] == "director"):
            if any(target[key] != fields[key] for key in ("role", "department", "branch")):
                raise HTTPException(403, "Không thể đổi quyền hoặc nơi làm việc của tài khoản này.")
        if form.role == "driver" and (form.department, form.branch) != ("ops", "kho_go_vap"):
            raise HRFailure("validation_failed", "Tài xế phải thuộc phòng Vận hành tại Kho Gò Vấp.")
        if "manager_id" in form.model_fields_set and form.manager_id != (target or {}).get("manager_id"):
            if target and (employee_id == identity["user_id"] or target["role"] == "director"):
                raise HTTPException(403, "Không thể đổi quản lý của tài khoản này.")
            self._validate_manager(employees, employee_id, form.manager_id)
            fields["manager_id"] = form.manager_id
        if any(
            e["employee_id"] != employee_id and e["name"] == name and e["branch"] == form.branch
            for e in employees.values()
        ):
            raise HTTPException(409, "Họ tên đã được sử dụng tại nơi làm việc này.")
        if target is None:
            number = (
                max((int(key[4:]) for key in employees if key.startswith("emp_") and key[4:].isdigit()), default=0) + 1
            )
            # Hàm tạo hiện tại cấp mã dựa trên bảng nhân viên. Cấp riêng từ cả hai kho dữ liệu.
            employee_id = f"emp_{number:03d}"
            target = {
                "employee_id": employee_id,
                "email": f"emp{number:03d}@gomoc.example",
                "status": "active",
                "created_by": identity["user_id"],
                "manager_id": None,
            }
            days = max(1, round(self.repo.ANNUAL_DAYS * (13 - form.joined_date.month) / 12))
            db.execute(
                "INSERT INTO balances(employee_id,year,annual_days) VALUES (?,?,?)",
                (employee_id, form.joined_date.year, str(days)),
            )
        return target | fields, employee_id

    @staticmethod
    def _validate_manager(employees, employee_id, manager_id):
        if manager_id is None:
            return
        manager = employees.get(manager_id)
        if not manager or manager["status"] != "active" or manager["role"] not in ("manager", "director"):
            raise HRFailure("validation_failed", "Chọn quản lý hoặc giám đốc đang hoạt động.")
        seen = {employee_id}
        while manager_id:
            if manager_id in seen:
                raise HRFailure("validation_failed", "Quan hệ quản lý bị lặp.")
            seen.add(manager_id)
            manager_id = employees.get(manager_id, {}).get("manager_id")

    def _save_account(self, db, account, employee_id, username, salt, hashed, target):
        legacy = self.codes_by_employee.get(employee_id)
        old_name = account["username"] if account else legacy
        if not username:
            if old_name or not target or hashed:
                raise HRFailure("validation_failed", "Nhập tên đăng nhập.")
            return
        if self.demo_codes.get(username, employee_id) != employee_id:
            raise HTTPException(409, "Tên đăng nhập đã được sử dụng.")
        if not hashed:
            if username == old_name:
                return
            if not account:
                raise HRFailure("validation_failed", "Nhập mật khẩu khi cấp tài khoản.")
            salt, hashed = account["salt"], account["password_hash"]
        if db.execute(
            "SELECT 1 FROM web_employee_accounts WHERE username=? AND employee_id<>?", (username, employee_id)
        ).fetchone():
            raise HTTPException(409, "Tên đăng nhập đã được sử dụng.")
        db.execute(
            """INSERT INTO web_employee_accounts VALUES (?,?,?,?,1)
               ON CONFLICT(employee_id) DO UPDATE SET username=excluded.username, salt=excluded.salt,
               password_hash=excluded.password_hash, revision=revision+1""",
            (employee_id, username, salt, hashed),
        )

    def _sync_company(self, db, employee_id, record):
        db.execute(
            """INSERT INTO company.employees
               (employee_id,name,department,role,branch,email,phone,status,joined_date,manager_id)
               VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(employee_id) DO UPDATE SET
               name=excluded.name, department=excluded.department, role=excluded.role, branch=excluded.branch,
               status=excluded.status, joined_date=excluded.joined_date, manager_id=excluded.manager_id""",
            (
                employee_id,
                *(record[k] for k in ("name", "department", "role", "branch", "email")),
                record.get("phone") or "",
                record["status"],
                record["joined_date"],
                record.get("manager_id"),
            ),
        )
