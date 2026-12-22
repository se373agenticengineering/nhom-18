"""SQLite-backed fictional HR data with guarded approval transactions."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from opsagent.policy.engine import get_engine

from .schemas import HRFailure, Identity


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def identity_dict(identity):
    return (
        Identity.model_validate(identity).model_dump()
        if isinstance(identity, dict)
        else Identity.model_validate(identity.model_dump()).model_dump()
    )


def _employee_title(fields):
    return (
        f"Hồ sơ nhân viên mới: {fields.get('name', '')} · {fields.get('department', '')} · "
        f"{fields.get('role', '')} · {fields.get('branch', '')}"
    )


def shift_sort_key(shift: dict[str, Any]) -> tuple[str, str, str, str]:
    """Chuẩn hoá bản ghi ca làm từ `hr_mcp` (ISO starts_at/ends_at) hoặc `hr.db` (start_time/end_time)."""
    work_date = str(shift.get("work_date") or shift.get("shift_date") or "")
    emp_id = str(shift.get("employee_id") or "")
    starts = str(shift.get("starts_at") or shift.get("start_time") or "")
    ends = str(shift.get("ends_at") or shift.get("end_time") or "")
    if "T" in starts:
        starts = starts.split("T", 1)[1][:5]
    if "T" in ends:
        ends = ends.split("T", 1)[1][:5]
    return work_date, emp_id, starts, ends


def merge_company_shifts(shifts, company_db, date_from, date_to, branch=None, employee_id=None):
    """Bổ sung ca từ dữ liệu công ty trong phạm vi đã được kiểm quyền."""
    if company_db is None or not company_db.is_file():
        return shifts

    query = (
        "SELECT shift_id, employee_id, branch, shift_date AS work_date, shift_type, start_time, end_time "
        "FROM shifts WHERE shift_date BETWEEN ? AND ?"
    )
    params = [date_from, date_to]
    if branch:
        query += " AND branch = ?"
        params.append(branch)
    if employee_id:
        query += " AND employee_id = ?"
        params.append(employee_id)

    with closing(sqlite3.connect(company_db)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(query + " ORDER BY shift_date, start_time, employee_id", params).fetchall()

    merged = list(shifts)
    seen = {shift_sort_key(shift) for shift in shifts}
    for row in rows:
        shift = dict(row)
        key = shift_sort_key(shift)
        if key not in seen:
            day = date.fromisoformat(shift["work_date"])
            start = datetime.combine(day, time.fromisoformat(shift["start_time"]))
            end = datetime.combine(day, time.fromisoformat(shift["end_time"]))
            if end < start:
                end += timedelta(days=1)
            shift["starts_at"] = start.isoformat() + "+07:00"
            shift["ends_at"] = end.isoformat() + "+07:00"
            merged.append(shift)
            seen.add(key)
    return merged


OFFICE_BRANCH = "hq"
OFFICE_WEEKDAYS = (0, 1, 2, 3, 4)  # hr-01-noi-quy-lao-dong §2.1: trụ sở làm việc thứ Hai đến thứ Sáu


def _vn_date(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def _sql_balance_num(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


# QC-HR-03 §2.3: từ 15/12 đến hết Tết Nguyên đán (Tết 2027 rơi vào 06/02/2027)
DEFAULT_PEAK_SEASONS = [{"from": "2026-12-15", "to": "2027-02-14"}]


class HRRepository:
    def __init__(self, db_path, fixture_dir, *, company_db=None):
        self.db_path = Path(db_path)
        self.company_db = Path(company_db) if company_db is not None else None
        self.fixture_dir = Path(fixture_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _has_table(db, name):
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    def pending_account_username_exists(self, db, username):
        if (
            self._has_table(db, "pending_employee_accounts")
            and db.execute("SELECT 1 FROM pending_employee_accounts WHERE username=?", (username,)).fetchone()
        ):
            return True
        for (payload,) in db.execute("SELECT payload FROM employee_requests WHERE status='pending_approval'"):
            account = json.loads(payload).get("account")
            if isinstance(account, dict) and account.get("username") == username:
                return True
        return False

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def seed(self):
        """Initialize a new DB once; never reset approved or live data."""
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS employees (employee_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS balances (employee_id TEXT, year INTEGER, annual_days TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(employee_id,year));
            CREATE TABLE IF NOT EXISTS shifts (shift_id TEXT PRIMARY KEY, employee_id TEXT, branch TEXT,
                work_date TEXT, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS attendance (attendance_id TEXT PRIMARY KEY, employee_id TEXT,
                branch TEXT, work_date TEXT, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS employee_requests (request_id TEXT PRIMARY KEY, requested_by TEXT NOT NULL,
                approver_user_id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
                decided_at TEXT, decision_note TEXT);
            CREATE TABLE IF NOT EXISTS approvals (approval_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
                requested_by TEXT NOT NULL, approver_user_id TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT NOT NULL, payload_hash TEXT NOT NULL, created_at TEXT NOT NULL, decided_at TEXT,
                decision_note TEXT, expires_at TEXT NOT NULL, handed_over_from TEXT);
            CREATE TABLE IF NOT EXISTS leave_updates (record_id TEXT PRIMARY KEY,
                approval_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL UNIQUE, employee_id TEXT NOT NULL,
                applied_at TEXT NOT NULL);
            """)
            approval_cols = {r[1] for r in db.execute("PRAGMA table_info(approvals)").fetchall()}
            if "handed_over_from" not in approval_cols:
                db.execute("ALTER TABLE approvals ADD COLUMN handed_over_from TEXT")
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT value FROM metadata WHERE key='initialized'").fetchone():
                return

            def load(name):
                return json.loads((self.fixture_dir / name).read_text(encoding="utf-8"))

            for employee in load("employees.json"):
                db.execute(
                    "INSERT INTO employees VALUES (?,?)",
                    (employee["employee_id"], canonical(employee)),
                )
            for balance in load("leave_balances.json"):
                db.execute(
                    "INSERT INTO balances(employee_id,year,annual_days) VALUES (?,?,?)",
                    (balance["employee_id"], balance["year"], balance["annual_days"]),
                )
            for shift in load("shift_schedule.json"):
                db.execute(
                    "INSERT INTO shifts VALUES (?,?,?,?,?)",
                    (
                        shift["shift_id"],
                        shift["employee_id"],
                        shift["branch"],
                        shift["work_date"],
                        canonical(shift),
                    ),
                )
            attendance = load("attendance.json")
            for record in attendance["records"]:
                db.execute(
                    "INSERT INTO attendance VALUES (?,?,?,?,?)",
                    (
                        record["attendance_id"],
                        record["employee_id"],
                        record["branch"],
                        record["work_date"],
                        canonical(record),
                    ),
                )
            for key, value in [
                ("policy", load("policy.json")),
                ("observed_at", attendance["observed_at"]),
                ("initialized", True),
            ]:
                db.execute("INSERT INTO metadata VALUES (?,?)", (key, canonical(value)))

    @property
    def policy(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key='policy'").fetchone()
        if row is None:
            raise HRFailure("not_found", "Chưa có quy chế nhân sự.")
        return json.loads(row[0])

    def _company_table_exists(self, table_name: str) -> bool:
        if self.company_db is None or not self.company_db.is_file():
            return False
        if self.company_db.resolve() == self.db_path.resolve():
            return False
        with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
            row = cdb.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,),
            ).fetchone()
        return row is not None

    def employee(self, employee_id):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM employees WHERE employee_id=?", (employee_id,)).fetchone()
        if row is not None:
            result = json.loads(row[0])
        elif self._company_table_exists("employees"):
            with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
                cdb.row_factory = sqlite3.Row
                crow = cdb.execute(
                    "SELECT employee_id, name, department, role, branch, email, phone, status, joined_date, manager_id "
                    "FROM employees WHERE employee_id=?",
                    (employee_id,),
                ).fetchone()
            if crow is None:
                raise HRFailure("not_found", "Không tìm thấy nhân viên.")
            result = dict(crow)
        else:
            raise HRFailure("not_found", "Không tìm thấy nhân viên.")
        return {k: v for k, v in result.items() if k not in {"salary", "payroll"}}

    def verify_identity(self, identity):
        who = identity_dict(identity)
        try:
            employee = self.employee(who["user_id"])
        except HRFailure as exc:
            raise HRFailure("policy_denied", "Không xác định được danh tính người dùng.") from exc
        if employee["status"] != "active" or any(who[k] != employee[k] for k in ["department", "role", "branch"]):
            raise HRFailure("policy_denied", "Danh tính không khớp hồ sơ nhân viên.")
        return who

    @staticmethod
    def hr_admin(who):
        return who["role"] == "director" or (who["department"] == "hr" and who["role"] == "manager")

    def authorize_employee(self, identity, employee_id):
        who = self.verify_identity(identity)
        target = self.employee(employee_id)
        if (
            who["user_id"] != employee_id
            and not self.hr_admin(who)
            and not (who["role"] == "manager" and target.get("manager_id") == who["user_id"])
        ):
            raise HRFailure("policy_denied", "Bạn không có quyền xem nhân viên này.")
        return who

    def authorize_branch(self, identity, branch):
        who = self.verify_identity(identity)
        if self.hr_admin(who):
            return who
        if who["role"] in get_engine().branch_scoped_roles and who["branch"] == branch:
            return who
        raise HRFailure("policy_denied", "Bạn không có quyền với chi nhánh này.")

    # ------------------------------------------------------------------ danh bạ nhân viên
    DEPARTMENTS = ("sales", "marketing", "hr", "finance", "cs", "ops")
    ROLES = ("staff", "manager", "driver")  # tạo giám đốc / admin không đi qua công cụ này
    BRANCHES = ("hq", "q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap")
    ANNUAL_DAYS = 14  # hr-03-quy-che-nghi-phep-2026 §1.1 (quy chế 2025 là 12)

    def list_employees(self, identity, branch=None):
        """HR quản lý / giám đốc thấy mọi người; quản lý thấy chi nhánh mình; nhân viên chỉ thấy bản thân."""
        who = self.verify_identity(identity)
        merged: dict[str, dict[str, Any]] = {}
        if self._company_table_exists("employees"):
            with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
                cdb.row_factory = sqlite3.Row
                for r in cdb.execute(
                    "SELECT employee_id, name, department, role, branch, email, phone, status, joined_date, manager_id "
                    "FROM employees ORDER BY employee_id"
                ):
                    merged[r["employee_id"]] = dict(r)
        with self.connect() as db:
            for r in db.execute("SELECT employee_id, payload FROM employees ORDER BY employee_id"):
                merged[r["employee_id"]] = json.loads(r["payload"])
        rows = [merged[k] for k in sorted(merged)]
        if self.hr_admin(who):
            visible = rows
        elif who["role"] == "manager":
            visible = [e for e in rows if e.get("branch") == who["branch"]]
        else:
            visible = [e for e in rows if e["employee_id"] == who["user_id"]]
        if branch:
            visible = [e for e in visible if e.get("branch") == branch]
        keep = ("employee_id", "name", "department", "role", "branch", "manager_id", "email", "status", "joined_date")
        return {"employees": [{k: e.get(k) for k in keep} for e in visible]}

    def create_employee(
        self,
        identity,
        name,
        department,
        role,
        branch,
        joined_date=None,
        manager_id=None,
        *,
        account: dict[str, Any] | None = None,
    ):
        """Thêm hồ sơ nhân viên mới (dữ liệu hư cấu). Chỉ quản lý nhân sự hoặc giám đốc."""
        who = self.verify_identity(identity)
        if not self.hr_admin(who):
            raise HRFailure("policy_denied", "Chỉ trưởng phòng Nhân sự hoặc giám đốc được tạo nhân viên.")
        name = " ".join(str(name or "").split())
        if not 2 <= len(name) <= 80:
            raise HRFailure("validation_failed", "Tên nhân viên phải từ 2 đến 80 ký tự.")
        if department not in self.DEPARTMENTS:
            raise HRFailure("validation_failed", "Phòng ban không tồn tại.")
        if role not in self.ROLES:
            raise HRFailure("validation_failed", "Vai trò phải là nhân viên, quản lý hoặc tài xế.")
        if role == "driver" and (department != "ops" or branch != "kho_go_vap"):
            raise HRFailure("validation_failed", "Tài xế phải thuộc phòng Vận hành ở kho Gò Vấp.")
        if branch not in self.BRANCHES:
            raise HRFailure("validation_failed", "Chi nhánh không tồn tại.")
        try:
            joined = date.fromisoformat(joined_date) if joined_date else datetime.now(UTC).date()
        except (TypeError, ValueError) as exc:
            raise HRFailure("validation_failed", "joined_date must be YYYY-MM-DD") from exc
        if manager_id:
            manager = self.employee(manager_id)
            if manager.get("role") not in ("manager", "director") or manager.get("status") != "active":
                raise HRFailure("validation_failed", "manager_id must be an active manager")
        has_company_emp = self._company_table_exists("employees")
        with self.connect() as db:
            if has_company_emp:
                db.execute("ATTACH DATABASE ? AS company", (str(self.company_db),))
            db.execute("BEGIN IMMEDIATE")
            existing_rows: dict[str, dict[str, Any]] = {}
            if has_company_emp:
                for crow in db.execute(
                    "SELECT employee_id, name, department, role, branch, status FROM company.employees"
                ):
                    existing_rows[crow[0]] = {
                        "employee_id": crow[0],
                        "name": crow[1],
                        "department": crow[2],
                        "role": crow[3],
                        "branch": crow[4],
                        "status": crow[5],
                    }
            for r in db.execute("SELECT employee_id, payload FROM employees"):
                existing_rows[r[0]] = json.loads(r[1])
            duplicate = any(
                emp.get("status", "active") == "active" and emp.get("name") == name and emp.get("branch") == branch
                for emp in existing_rows.values()
            )
            if duplicate:
                raise HRFailure("validation_failed", "Chi nhánh này đã có nhân viên trùng tên.")
            approver = self._hr_approver(db, who["user_id"], existing_rows)
            request: dict[str, Any] = {
                "name": name,
                "department": department,
                "role": role,
                "branch": branch,
                "manager_id": manager_id or None,
                "joined_date": joined.isoformat(),
            }
            if account:
                username = account["username"]
                request["username"] = username
                if self.pending_account_username_exists(db, username) or (
                    self._has_table(db, "web_employee_accounts")
                    and db.execute("SELECT 1 FROM web_employee_accounts WHERE username=?", (username,)).fetchone()
                ):
                    raise HRFailure("conflict", "Tên đăng nhập đã được sử dụng.")
            request_id = f"empreq_{uuid4().hex[:12]}"
            db.execute(
                "INSERT INTO employee_requests VALUES (?,?,?,?,?,?,NULL,NULL)",
                (
                    request_id,
                    who["user_id"],
                    approver,
                    "pending_approval",
                    canonical(request),
                    datetime.now(UTC).isoformat(),
                ),
            )
            if account:
                db.execute(
                    "INSERT INTO pending_employee_accounts VALUES (?,?,?,?)",
                    (request_id, account["username"], account["salt"], account["password_hash"]),
                )
        # Chưa ghi hồ sơ: chờ người duyệt (giám đốc) chấp thuận, xem decide_employee_request.
        out = {
            "status": "pending_approval",
            "request_id": request_id,
            "approver_user_id": approver,
            "name": name,
            "branch": branch,
        }
        if account and account.get("username"):
            out["username"] = account["username"]
        return out

    def _hr_approver(self, db, requester_id, merged_employees: dict[str, dict[str, Any]] | None = None):
        if merged_employees is None:
            merged_employees = {
                r[0]: json.loads(r[1])
                for r in db.execute("SELECT employee_id, payload FROM employees ORDER BY employee_id")
            }
        for emp_id in sorted(merged_employees):
            emp = merged_employees[emp_id]
            if emp.get("role") == "director" and emp.get("status") == "active" and emp_id != requester_id:
                return emp_id
        raise HRFailure("validation_failed", "Không có giám đốc đang làm việc để duyệt yêu cầu này.")

    def employee_requests(self, identity, status="pending_approval"):
        """Yêu cầu tạo nhân viên liên quan người gọi (là người duyệt hoặc người gửi)."""
        who = self.verify_identity(identity)
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM employee_requests WHERE (approver_user_id=? OR requested_by=?) ORDER BY created_at",
                (who["user_id"], who["user_id"]),
            ).fetchall()
            pending_usernames = (
                dict(db.execute("SELECT request_id, username FROM pending_employee_accounts"))
                if self._has_table(db, "pending_employee_accounts")
                else {}
            )
        items = []
        for row in rows:
            if status is not None and row["status"] != status:
                continue
            raw_payload = json.loads(row["payload"])
            acct = raw_payload.pop("account", None)
            if isinstance(acct, dict) and acct.get("username"):
                raw_payload["username"] = acct["username"]
            if row["request_id"] in pending_usernames:
                raw_payload["username"] = pending_usernames[row["request_id"]]
            items.append(
                {
                    "approval_id": row["request_id"],
                    "kind": "employee_request",
                    "status": row["status"],
                    "requested_by": row["requested_by"],
                    "approver_user_id": row["approver_user_id"],
                    "created_at": row["created_at"],
                    "payload": raw_payload,
                    "title": _employee_title(raw_payload),
                }
            )
        return items

    def has_employee_request(self, request_id):
        with self.connect() as db:
            row = db.execute("SELECT 1 FROM employee_requests WHERE request_id=?", (request_id,)).fetchone()
        return row is not None

    def decide_employee_request(self, identity, request_id, decision, note=""):
        """Giám đốc duyệt/từ chối yêu cầu tạo nhân viên. Chỉ khi duyệt mới ghi hồ sơ và số dư phép."""
        who = self.verify_identity(identity)
        if decision not in {"approved", "rejected"}:
            raise HRFailure("validation_failed", "Quyết định không hợp lệ.")
        has_company_emp = self._company_table_exists("employees")
        has_company_bal = self._company_table_exists("leave_balance")
        with self.connect() as db:
            if has_company_emp or has_company_bal:
                db.execute("ATTACH DATABASE ? AS company", (str(self.company_db),))
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM employee_requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise HRFailure("not_found", "Không tìm thấy yêu cầu tạo nhân viên.")
            if who["role"] != "director" or row["approver_user_id"] != who["user_id"]:
                raise HRFailure("policy_denied", "Chỉ giám đốc được chỉ định mới được quyết định yêu cầu này.")
            if row["status"] != "pending_approval":
                if row["status"] == decision:
                    return {"request_id": request_id, "status": row["status"]}
                raise HRFailure("validation_failed", "Yêu cầu đã được quyết định trước đó.")
            has_pending_accounts = self._has_table(db, "pending_employee_accounts")
            if decision == "rejected":
                db.execute(
                    "UPDATE employee_requests SET status='rejected',decided_at=?,decision_note=? WHERE request_id=?",
                    (datetime.now(UTC).isoformat(), note[:1000], request_id),
                )
                if has_pending_accounts:
                    db.execute("DELETE FROM pending_employee_accounts WHERE request_id=?", (request_id,))
                return {"request_id": request_id, "status": "rejected"}
            fields = json.loads(row["payload"])
            if has_pending_accounts:
                pending = db.execute(
                    "SELECT username, salt, password_hash FROM pending_employee_accounts WHERE request_id=?",
                    (request_id,),
                ).fetchone()
                if pending is not None:
                    fields["account"] = dict(pending)
            record = self._insert_employee(
                db,
                fields,
                who,
                row["requested_by"],
                has_company_emp=has_company_emp,
                has_company_bal=has_company_bal,
            )
            if has_pending_accounts:
                db.execute("DELETE FROM pending_employee_accounts WHERE request_id=?", (request_id,))
            db.execute(
                "UPDATE employee_requests SET status='approved',decided_at=?,decision_note=? WHERE request_id=?",
                (datetime.now(UTC).isoformat(), note[:1000], request_id),
            )
        public = {k: v for k, v in record.items() if k not in ("created_by", "status")}
        return {"request_id": request_id, "status": "approved", "employee_status": record["status"], **public}

    def _insert_employee(
        self,
        db,
        fields,
        who,
        created_by,
        *,
        has_company_emp: bool = False,
        has_company_bal: bool = False,
    ):
        # Kiểm lại trùng trong cùng transaction duyệt: hai phiếu cùng tên/chi nhánh có thể cùng đang chờ.
        merged_rows: dict[str, dict[str, Any]] = {}
        if has_company_emp:
            for crow in db.execute("SELECT employee_id, name, branch, status, role FROM company.employees"):
                merged_rows[crow["employee_id"]] = dict(crow)
        for r in db.execute("SELECT employee_id, payload FROM employees"):
            merged_rows[r[0]] = json.loads(r[1])
        manager_id = fields.get("manager_id")
        if manager_id:
            manager = merged_rows.get(manager_id)
            if not manager or manager.get("status") != "active" or manager.get("role") not in ("manager", "director"):
                raise HRFailure(
                    "validation_failed",
                    "Quản lý trực tiếp đã thay đổi vai trò hoặc không còn hoạt động. Vui lòng tạo lại phiếu.",
                )
        if any(
            emp.get("status", "active") == "active"
            and emp.get("name") == fields["name"]
            and emp.get("branch") == fields["branch"]
            for emp in merged_rows.values()
        ):
            raise HRFailure("validation_failed", "Chi nhánh này đã có nhân viên trùng tên.")
        joined = date.fromisoformat(fields["joined_date"])
        numbers = [int(eid[4:]) for eid in merged_rows if eid.startswith("emp_") and eid[4:].isdigit()]
        number = max(numbers, default=0) + 1
        employee_id = f"emp_{number:03d}"
        record = {
            "employee_id": employee_id,
            "name": fields["name"],
            "department": fields["department"],
            "role": fields["role"],
            "branch": fields["branch"],
            "manager_id": fields.get("manager_id"),
            "email": f"emp{number:03d}@gomoc.example",
            "status": "active",
            "joined_date": joined.isoformat(),
            "created_by": created_by,
            "approved_by": who["user_id"],
        }
        if has_company_emp:
            record["web_company_linked"] = True
        try:
            db.execute("INSERT INTO employees VALUES (?,?)", (employee_id, canonical(record)))
        except sqlite3.IntegrityError as exc:
            raise HRFailure("conflict", "Mã nhân viên vừa bị trùng, vui lòng thử lại") from exc
        if has_company_emp:
            db.execute(
                """INSERT INTO company.employees
                   (employee_id,name,department,role,branch,email,phone,status,joined_date,manager_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(employee_id) DO UPDATE SET
                   name=excluded.name, department=excluded.department, role=excluded.role, branch=excluded.branch,
                   status=excluded.status, joined_date=excluded.joined_date, manager_id=excluded.manager_id""",
                (
                    employee_id,
                    record["name"],
                    record["department"],
                    record["role"],
                    record["branch"],
                    record["email"],
                    "",
                    record["status"],
                    record["joined_date"],
                    record["manager_id"],
                ),
            )
        # Phép năm tính theo tháng còn lại của năm vào làm (14 ngày/năm).
        days = max(1, round(self.ANNUAL_DAYS * (13 - joined.month) / 12))
        db.execute(
            "INSERT INTO balances(employee_id,year,annual_days) VALUES (?,?,?)",
            (employee_id, joined.year, str(days)),
        )
        if has_company_bal:
            db.execute(
                """INSERT INTO company.leave_balance
                   (employee_id,year,annual_leave_total,annual_leave_used,annual_leave_remaining)
                   VALUES (?,?,?,?,?) ON CONFLICT(employee_id,year) DO UPDATE SET
                   annual_leave_total=excluded.annual_leave_total,
                   annual_leave_used=excluded.annual_leave_used,
                   annual_leave_remaining=excluded.annual_leave_remaining""",
                (employee_id, joined.year, days, 0, days),
            )
        account = fields.get("account")
        username = None
        if isinstance(account, dict) and account.get("username"):
            username = str(account["username"]).lower()
            db.execute("""CREATE TABLE IF NOT EXISTS web_employee_accounts (
                employee_id TEXT PRIMARY KEY REFERENCES employees(employee_id),
                username TEXT NOT NULL UNIQUE,
                salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                revision INTEGER NOT NULL)""")
            try:
                db.execute(
                    "INSERT INTO web_employee_accounts VALUES (?,?,?,?,1)",
                    (employee_id, username, account["salt"], account["password_hash"]),
                )
            except sqlite3.IntegrityError as exc:
                raise HRFailure("validation_failed", "Tên đăng nhập đã được sử dụng.") from exc
        out = record | {"annual_days": days}
        if username:
            out["username"] = username
        return out

    def balances(self, employee_id, year):
        if self._company_table_exists("leave_balance"):
            with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
                cdb.row_factory = sqlite3.Row
                crow = cdb.execute(
                    "SELECT employee_id, year, annual_leave_remaining "
                    "FROM leave_balance WHERE employee_id=? AND year=?",
                    (employee_id, year),
                ).fetchone()
            if crow is not None:
                return {
                    "employee_id": crow["employee_id"],
                    "year": crow["year"],
                    "annual_days": str(crow["annual_leave_remaining"]),
                    "version": 1,
                }
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM balances WHERE employee_id=? AND year=?",
                (employee_id, year),
            ).fetchone()
        if row is not None:
            return dict(row)
        raise HRFailure("not_found", "Chưa có số dư phép của năm này.")

    @staticmethod
    def validate_dates(date_from, date_to):
        try:
            start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
            if start > end:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise HRFailure("validation_failed", "Khoảng ngày không hợp lệ.") from exc

    def shifts(self, branch, date_from, date_to, employee_id=None):
        self.validate_dates(date_from, date_to)
        query = "SELECT payload FROM shifts WHERE branch=? AND work_date BETWEEN ? AND ?"
        args = [branch, date_from, date_to]
        if employee_id:
            query += " AND employee_id=?"
            args.append(employee_id)
        with self.connect() as db:
            rows = db.execute(query + " ORDER BY work_date,employee_id", args).fetchall()
        shifts = [json.loads(r[0]) for r in rows]
        return merge_company_shifts(shifts, self.company_db, date_from, date_to, branch, employee_id)

    def leave_work_days(self, employee, date_from, date_to, shifts=None):
        """Ca phải nghỉ để tính ngày phép. Trụ sở không xếp ca nên tính theo ngày làm việc cố định."""
        if shifts is None:
            shifts = self.shifts(employee["branch"], date_from, date_to, employee["employee_id"])
        if employee["branch"] != OFFICE_BRANCH:
            return shifts
        known = {s["work_date"] for s in shifts}
        holidays = set(self.policy.get("holidays", []))
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        return shifts + [
            {"shift_id": f"office:{employee['employee_id']}:{day}", "work_date": str(day)}
            for day in days
            if day.weekday() in OFFICE_WEEKDAYS and str(day) not in holidays and str(day) not in known
        ]

    def leave_conflicts(
        self, employee_id, date_from, date_to, session, *, statuses=("pending_approval", "approved"), db=None, skip=None
    ):
        """Đơn đã gửi hoặc đã duyệt trùng ngày; sáng và chiều cùng ngày không tính là trùng."""
        if db is None:
            with self.connect() as conn:
                return self.leave_conflicts(
                    employee_id, date_from, date_to, session, statuses=statuses, db=conn, skip=skip
                )
        now = datetime.now(UTC)
        found = []
        for row in db.execute(
            "SELECT approval_id, status, payload, expires_at FROM approvals WHERE requested_by=? ORDER BY created_at",
            (employee_id,),
        ):
            if row["approval_id"] == skip or row["status"] not in statuses:
                continue
            if row["status"] == "pending_approval" and datetime.fromisoformat(row["expires_at"]) < now:
                continue
            old = json.loads(row["payload"])
            first, last = max(date_from, old["date_from"]), min(date_to, old["date_to"])
            if first > last or {session, old.get("session") or "full_day"} == {"morning", "afternoon"}:
                continue
            found.append(
                {"approval_id": row["approval_id"], "status": row["status"], "date_from": first, "date_to": last}
            )
        return found

    def unpaid_days_in_year(self, employee_id, year):
        """Tổng ngày nghỉ không lương đã gửi (chờ duyệt, chưa hết hạn) hoặc đã duyệt trong năm."""
        now = datetime.now(UTC)
        total = Decimal(0)
        target_year = int(year)
        with self.connect() as db:
            rows = db.execute(
                "SELECT status, payload, expires_at FROM approvals WHERE requested_by=?", (employee_id,)
            ).fetchall()
        for row in rows:
            if row["status"] not in ("pending_approval", "approved"):
                continue
            if row["status"] == "pending_approval" and datetime.fromisoformat(row["expires_at"]) < now:
                continue
            old = json.loads(row["payload"])
            if old.get("leave_type") != "unpaid":
                continue
            d_from = str(old.get("date_from") or "")
            d_to = str(old.get("date_to") or d_from)
            if not d_from:
                continue
            if d_from[:4] == d_to[:4]:
                if d_from[:4] == str(target_year):
                    total += Decimal(old.get("requested_days") or 0)
            elif d_from[:4] <= str(target_year) <= d_to[:4]:
                days = self.leave_work_days(self.employee(employee_id), d_from, d_to)
                fraction = Decimal(self.policy["sessions"][old.get("session") or "full_day"])
                total += sum(
                    (fraction for d in {s["work_date"] for s in days} if date.fromisoformat(d).year == target_year),
                    Decimal(0),
                )
        return total

    @staticmethod
    def leave_conflict_text(conflict):
        first, last = _vn_date(conflict["date_from"]), _vn_date(conflict["date_to"])
        days = f"ngày {first}" if first == last else f"từ {first} đến {last}"
        state = "đã được duyệt" if conflict["status"] == "approved" else "đang chờ duyệt"
        return f"Bạn đã có đơn nghỉ {days} {state} ({conflict['approval_id']}), nên không gửi thêm đơn trùng ngày."

    def attendance(self, branch, date_from, date_to, employee_id=None):
        self.validate_dates(date_from, date_to)
        query = "SELECT payload FROM attendance WHERE branch=? AND work_date BETWEEN ? AND ?"
        args = [branch, date_from, date_to]
        if employee_id:
            query += " AND employee_id=?"
            args.append(employee_id)
        with self.connect() as db:
            rows = db.execute(query + " ORDER BY work_date,employee_id", args).fetchall()
            observed = json.loads(db.execute("SELECT value FROM metadata WHERE key='observed_at'").fetchone()[0])
        records = [json.loads(r[0]) for r in rows]
        extra = self._company_attendance(branch, date_from, date_to, employee_id, records)
        live = bool(extra) or self._company_has_attendance(branch)
        if live:
            from opsagent.graph.classify import current_time

            # Dữ liệu công ty chạy theo ngày thực, không theo mốc `observed_at` cố định của fixture
            observed = max(observed, current_time().isoformat(timespec="seconds"), key=datetime.fromisoformat)
        return {"observed_at": observed, "records": records + extra, "live": live}

    def _company_has_attendance(self, branch):
        if not self._company_table_exists("attendance"):
            return False
        with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
            return cdb.execute("SELECT 1 FROM attendance WHERE branch=? LIMIT 1", (branch,)).fetchone() is not None

    def _company_attendance(self, branch, date_from, date_to, employee_id, known):
        """Chấm công từ `hr.db` của công ty, gắn với ca cùng người cùng ngày; bản ghi của fixture được ưu tiên."""
        if not self._company_table_exists("attendance"):
            return []
        query = (
            "SELECT attendance_id, employee_id, branch, work_date, check_in, check_out FROM attendance "
            "WHERE branch=? AND work_date BETWEEN ? AND ?"
        )
        args = [branch, date_from, date_to]
        if employee_id:
            query += " AND employee_id=?"
            args.append(employee_id)
        with closing(sqlite3.connect(self.company_db, timeout=10)) as cdb:
            cdb.row_factory = sqlite3.Row
            rows = cdb.execute(query + " ORDER BY work_date, employee_id", args).fetchall()
        if not rows:
            return []
        shifts = {}
        for shift in self.shifts(branch, date_from, date_to, employee_id):
            shifts.setdefault((shift["employee_id"], shift["work_date"]), shift)
        seen = {(r["employee_id"], r["work_date"]) for r in known}
        records = []
        for row in rows:
            key = (row["employee_id"], row["work_date"])
            if key in seen or key not in shifts:
                continue
            start = datetime.fromisoformat(shifts[key]["starts_at"])
            stamps = {}
            for name in ("check_in", "check_out"):
                clock = row[name]
                stamp = datetime.fromisoformat(f"{row['work_date']}T{clock}+07:00") if clock else None
                if name == "check_out" and stamp is not None and stamp < start:
                    stamp += timedelta(days=1)  # tan ca sau nửa đêm
                stamps[name] = stamp.isoformat() if stamp else None
            records.append(dict(row) | {"shift_id": shifts[key]["shift_id"]} | stamps)
        return records

    def context_version(
        self,
        employee_id,
        date_from,
        date_to,
        *,
        include_manager: bool = False,
        manager_id_override: str | None = None,
    ):
        employee = self.employee(employee_id)
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        balances = [self.balances(employee_id, year) for year in range(start.year, end.year + 1)]
        if include_manager:
            employee_payload = (
                employee | {"manager_id": manager_id_override} if manager_id_override is not None else employee
            )
        else:
            employee_payload = {k: v for k, v in employee.items() if k != "manager_id"}
        return digest(
            {
                # Bàn giao quản lý đổi cả manager_id lẫn approver_user_id (kiểm ở apply_leave),
                # nên mặc định bỏ manager_id khỏi hash; giữ nhánh include_manager=True để tương thích đơn cũ.
                "employee": employee_payload,
                "balances": balances,
                "shifts": self.shifts(employee["branch"], date_from, date_to, employee_id),
                "policy": self.policy,
            }
        )

    @staticmethod
    def approval_row(row):
        if row is None:
            raise HRFailure("not_found", "Không tìm thấy phiếu duyệt.")
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        result["kind"] = "leave_request"
        payload = result["payload"]
        days = ["/".join(reversed(str(payload[k]).split("-"))) for k in ("date_from", "date_to") if payload.get(k)]
        result["title"] = " ".join(["Đơn nghỉ phép", " – ".join(dict.fromkeys(days))]).strip()
        return result

    def get_approval(self, approval_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        return self.approval_row(row)

    def create_approval(self, run_id, identity, decision):
        who = self.authorize_employee(identity, decision["employee_id"])
        if who["user_id"] != decision["employee_id"]:
            raise HRFailure("policy_denied", "Chỉ chính nhân viên được gửi đơn nghỉ của mình.")
        if decision["recommendation"] == "needs_info":
            raise HRFailure(
                "validation_failed",
                "Đơn còn thiếu thông tin nên chưa gửi duyệt được.",
            )
        manager = self.employee(who["user_id"]).get("manager_id")
        if not manager:
            raise HRFailure("not_found", "Chưa cấu hình quản lý trực tiếp cho nhân viên này.")
        self.employee(manager)
        if decision.get("leave_type") == "unpaid":
            # QC-HR-03 §4.2: nghỉ không lương do giám đốc duyệt
            with self.connect() as db:
                manager = self._hr_approver(db, who["user_id"])
        payload = dict(decision)
        payload["context_version"] = payload.get("context_version") or self.context_version(
            who["user_id"], payload["date_from"], payload["date_to"]
        )
        now = datetime.now(UTC)
        ttl_hours = self.policy.get("approval_ttl_hours")
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or ttl_hours <= 0:
            raise HRFailure("validation_failed", "Chưa cấu hình thời hạn phiếu duyệt.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM approvals WHERE run_id=?", (run_id,)).fetchone()
            if existing:
                if existing["payload_hash"] != digest(payload) or existing["requested_by"] != who["user_id"]:
                    raise HRFailure(
                        "validation_failed",
                        "Lượt chạy này đã gắn với một phiếu duyệt khác.",
                    )
                return self.approval_row(existing)
            conflicts = self.leave_conflicts(
                who["user_id"], payload["date_from"], payload["date_to"], payload.get("session") or "full_day", db=db
            )
            if conflicts:
                raise HRFailure("validation_failed", self.leave_conflict_text(conflicts[0]))
            approval_id = "apr_" + uuid4().hex
            db.execute(
                """INSERT INTO approvals (
                    approval_id, run_id, requested_by, approver_user_id, status,
                    payload, payload_hash, created_at, decided_at, decision_note, expires_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    approval_id,
                    run_id,
                    who["user_id"],
                    manager,
                    "pending_approval",
                    canonical(payload),
                    digest(payload),
                    now.isoformat(),
                    None,
                    None,
                    (now + timedelta(hours=ttl_hours)).isoformat(),
                ),
            )
        return self.get_approval(approval_id)

    def list_approvals(self, identity):
        who = self.verify_identity(identity)
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM approvals WHERE approver_user_id=? OR requested_by=? ORDER BY created_at",
                (who["user_id"], who["user_id"]),
            ).fetchall()
        return [self.approval_row(row) for row in rows]

    def decide_approval(self, approval_id, identity, decision, note=""):
        who = self.verify_identity(identity)
        if decision not in {"approved", "rejected"}:
            raise HRFailure("validation_failed", "Quyết định duyệt không hợp lệ.")
        if decision == "rejected" and not (note or "").strip():
            raise HRFailure("validation_failed", "Hãy ghi lý do từ chối đơn để nhân viên biết.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
            approval = self.approval_row(row)
            is_unpaid = approval["payload"].get("leave_type") == "unpaid"
            if approval["approver_user_id"] != who["user_id"]:
                raise HRFailure(
                    "policy_denied",
                    "Chỉ giám đốc được chỉ định mới được quyết định đơn nghỉ không lương này."
                    if is_unpaid
                    else "Chỉ quản lý trực tiếp được chỉ định mới được quyết định đơn này.",
                )
            if is_unpaid:
                if who["role"] != "director":
                    raise HRFailure("policy_denied", "Chỉ giám đốc được quyết định đơn nghỉ không lương.")
            else:
                if who["role"] not in ("manager", "director"):
                    raise HRFailure("policy_denied", "Người duyệt không còn giữ vai trò quản lý hoặc giám đốc.")
                if self.employee(approval["requested_by"]).get("manager_id") != who["user_id"]:
                    raise HRFailure("policy_denied", "Quản lý được chỉ định không còn phụ trách nhân viên này.")
            if approval["payload_hash"] != digest(approval["payload"]):
                raise HRFailure("validation_failed", "Nội dung phiếu duyệt đã bị thay đổi.")
            if approval["status"] != "pending_approval":
                if approval["status"] == decision:
                    return approval
                raise HRFailure("validation_failed", "Phiếu duyệt đã được quyết định trước đó.")
            if datetime.fromisoformat(approval["expires_at"]) < datetime.now(UTC):
                db.execute(
                    "UPDATE approvals SET status='expired',decided_at=? WHERE approval_id=?",
                    (datetime.now(UTC).isoformat(), approval_id),
                )
                # Persist this terminal state before returning the guarded error;
                # rollback on the error must not turn expired back into pending.
                db.commit()
                raise HRFailure("validation_failed", "Phiếu duyệt đã hết hạn.")
            if decision == "approved":
                self._reject_overlap(db, approval_id, approval)
                self._reject_peak_season(db, approval_id, approval)
            db.execute(
                "UPDATE approvals SET status=?,decided_at=?,decision_note=? WHERE approval_id=?",
                (decision, datetime.now(UTC).isoformat(), note[:1000], approval_id),
            )
        return self.get_approval(approval_id)

    def _reject_peak_season(self, db, approval_id, approval):
        """QC-HR-03 §2.3: trong mùa cao điểm mỗi quán chỉ duyệt tối đa 1 người nghỉ cùng lúc."""
        payload = approval["payload"]
        seasons = self.policy.get("peak_seasons", DEFAULT_PEAK_SEASONS)
        branch = self.employee(approval["requested_by"]).get("branch")
        for season in seasons:
            first, last = max(payload["date_from"], season["from"]), min(payload["date_to"], season["to"])
            if first > last:
                continue
            for row in db.execute("SELECT approval_id, requested_by, payload FROM approvals WHERE status='approved'"):
                if row["approval_id"] == approval_id or row["requested_by"] == approval["requested_by"]:
                    continue
                other = json.loads(row["payload"])
                if max(first, other["date_from"]) > min(last, other["date_to"]):
                    continue
                if self.employee(row["requested_by"]).get("branch") != branch:
                    continue
                raise HRFailure(
                    "validation_failed",
                    f"Mùa cao điểm ({_vn_date(season['from'])} đến {_vn_date(season['to'])}): "
                    f"quán {branch} đã có người nghỉ được duyệt trùng ngày ({row['approval_id']}), "
                    "mỗi quán chỉ duyệt tối đa 1 người cùng lúc. Hãy từ chối hoặc đề nghị đổi ngày.",
                )

    def _reject_overlap(self, db, approval_id, approval):
        """Chặn duyệt hoặc trừ phép lần hai cho ngày đã có đơn khác được duyệt."""
        payload = approval["payload"]
        conflicts = self.leave_conflicts(
            approval["requested_by"],
            payload["date_from"],
            payload["date_to"],
            payload.get("session") or "full_day",
            statuses=("approved",),
            db=db,
            skip=approval_id,
        )
        if conflicts:
            raise HRFailure(
                "validation_failed",
                f"Ngày nghỉ này đã có trong đơn được duyệt {conflicts[0]['approval_id']}. Hãy từ chối đơn trùng.",
            )

    def apply_leave(self, approval_id, identity):
        who = self.verify_identity(identity)
        has_company_balances = self._company_table_exists("leave_balance")
        has_company_leave = self._company_table_exists("leave_requests")
        with self.connect() as db:
            if has_company_balances or has_company_leave:
                db.execute("ATTACH DATABASE ? AS company", (str(self.company_db),))
            db.execute("BEGIN IMMEDIATE")
            approval = self.approval_row(
                db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
            )
            payload = approval["payload"]
            if who["user_id"] not in {
                approval["requested_by"],
                approval["approver_user_id"],
            }:
                raise HRFailure("policy_denied", "Bạn không có quyền cập nhật đơn nghỉ này.")
            if approval["status"] != "approved":
                raise HRFailure("policy_denied", "Cần quản lý duyệt trước khi cập nhật dữ liệu nhân sự.")
            if approval["payload_hash"] != digest(payload):
                raise HRFailure("validation_failed", "Nội dung phiếu duyệt đã bị thay đổi.")
            existing = db.execute("SELECT * FROM leave_updates WHERE approval_id=?", (approval_id,)).fetchone()
            if existing:
                return {
                    "request_id": payload["request_id"],
                    "approval_id": approval_id,
                    "applied": True,
                    "already_applied": True,
                    "record_id": existing["record_id"],
                }
            self._reject_overlap(db, approval_id, approval)
            is_unpaid = payload.get("leave_type") == "unpaid"
            approver_emp = self.employee(approval["approver_user_id"])
            approver_valid = (
                approver_emp.get("role") == "director"
                if is_unpaid
                else (
                    approver_emp.get("role") in ("manager", "director")
                    and self.employee(approval["requested_by"]).get("manager_id") == approval["approver_user_id"]
                )
            )
            if approver_emp.get("status") != "active" or not approver_valid:
                raise HRFailure(
                    "policy_denied",
                    "Người duyệt không còn đủ thẩm quyền, hãy gửi lại đơn."
                    if is_unpaid
                    else "Quản lý trực tiếp đã thay đổi, hãy gửi lại đơn.",
                )
            expected_versions = {
                self.context_version(payload["employee_id"], payload["date_from"], payload["date_to"]),
                self.context_version(
                    payload["employee_id"],
                    payload["date_from"],
                    payload["date_to"],
                    include_manager=True,
                ),
            }
            handed_over_from = approval.get("handed_over_from")
            if handed_over_from:
                expected_versions.add(
                    self.context_version(
                        payload["employee_id"],
                        payload["date_from"],
                        payload["date_to"],
                        include_manager=True,
                        manager_id_override=handed_over_from,
                    )
                )
            if payload.get("context_version") not in expected_versions:
                raise HRFailure(
                    "validation_failed",
                    "Dữ liệu nhân sự đã thay đổi, cần gửi lại đơn để xét và duyệt lại.",
                )
            if payload["recommendation"] != "recommend_approve":
                raise HRFailure(
                    "validation_failed",
                    "Đơn này không đủ điều kiện để cập nhật dữ liệu nhân sự.",
                )
            # Recalculate from trusted shifts rather than trusting LLM quantities.
            policy = self.policy
            days = self.leave_work_days(self.employee(payload["employee_id"]), payload["date_from"], payload["date_to"])
            fraction = Decimal(policy["sessions"][payload.get("session", "full_day")])
            yearly = {}
            for day in {s["work_date"] for s in days}:
                year = date.fromisoformat(day).year
                yearly[year] = yearly.get(year, Decimal(0)) + fraction
            if not yearly or sum(yearly.values()) != Decimal(payload["requested_days"]):
                raise HRFailure(
                    "validation_failed",
                    "Số ngày nghỉ không khớp lịch ca.",
                )
            if policy["leave_types"][payload["leave_type"]]["deduct_balance"]:
                for year, amount in yearly.items():
                    row = db.execute(
                        "SELECT annual_days FROM balances WHERE employee_id=? AND year=?",
                        (payload["employee_id"], year),
                    ).fetchone()
                    crow = (
                        db.execute(
                            "SELECT annual_leave_used, annual_leave_remaining FROM company.leave_balance "
                            "WHERE employee_id=? AND year=?",
                            (payload["employee_id"], year),
                        ).fetchone()
                        if has_company_balances
                        else None
                    )
                    if crow is not None:
                        remaining = Decimal(str(crow["annual_leave_remaining"]))
                        if remaining < amount:
                            raise HRFailure(
                                "validation_failed",
                                "Số dư phép đã thay đổi hoặc không đủ.",
                            )
                        new_used = Decimal(str(crow["annual_leave_used"])) + amount
                        new_remaining = remaining - amount
                        db.execute(
                            "UPDATE company.leave_balance SET annual_leave_used=?, annual_leave_remaining=? "
                            "WHERE employee_id=? AND year=?",
                            (
                                _sql_balance_num(new_used),
                                _sql_balance_num(new_remaining),
                                payload["employee_id"],
                                year,
                            ),
                        )
                        db.execute(
                            """INSERT INTO balances(employee_id, year, annual_days, version)
                               VALUES (?, ?, ?, 1)
                               ON CONFLICT(employee_id, year) DO UPDATE SET
                               annual_days=excluded.annual_days, version=version+1""",
                            (payload["employee_id"], year, str(_sql_balance_num(new_remaining))),
                        )
                        continue
                    if row is not None:
                        if Decimal(row[0]) < amount:
                            raise HRFailure(
                                "validation_failed",
                                "Số dư phép đã thay đổi hoặc không đủ.",
                            )
                        db.execute(
                            "UPDATE balances SET annual_days=?,version=version+1 WHERE employee_id=? AND year=?",
                            (str(Decimal(row[0]) - amount), payload["employee_id"], year),
                        )
                        continue
                    raise HRFailure(
                        "validation_failed",
                        "Số dư phép đã thay đổi hoặc không đủ.",
                    )
            record_id = "leave_" + uuid4().hex
            try:
                db.execute(
                    "INSERT INTO leave_updates VALUES (?,?,?,?,?)",
                    (
                        record_id,
                        approval_id,
                        payload["request_id"],
                        payload["employee_id"],
                        datetime.now(UTC).isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise HRFailure("validation_failed", "Đơn nghỉ này đã được cập nhật trước đó.") from exc
            if has_company_leave:
                # Đồng bộ sang bảng đơn nghỉ của công ty để UC-01 ("ai nghỉ") và báo cáo UC-06 thấy đơn đã duyệt.
                db.execute(
                    """INSERT INTO company.leave_requests
                       (request_id, employee_id, date_from, date_to, reason, status, approval_id, created_at)
                       VALUES (?,?,?,?,?,'approved',?,?)
                       ON CONFLICT(request_id) DO UPDATE SET
                       date_from=excluded.date_from, date_to=excluded.date_to,
                       status='approved', approval_id=excluded.approval_id""",
                    (
                        payload["request_id"],
                        payload["employee_id"],
                        payload["date_from"],
                        payload["date_to"],
                        "Đơn nghỉ đã duyệt qua trợ lý HR",
                        approval_id,
                        datetime.now(UTC).isoformat(),
                    ),
                )
        return {
            "request_id": payload["request_id"],
            "approval_id": approval_id,
            "applied": True,
            "already_applied": False,
            "record_id": record_id,
        }
