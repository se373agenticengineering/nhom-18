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


def _sql_balance_num(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


class HRRepository:
    def __init__(self, db_path, fixture_dir, *, company_db=None):
        self.db_path = Path(db_path)
        self.company_db = Path(company_db) if company_db is not None else None
        self.fixture_dir = Path(fixture_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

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
                decision_note TEXT, expires_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS leave_updates (record_id TEXT PRIMARY KEY,
                approval_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL UNIQUE, employee_id TEXT NOT NULL,
                applied_at TEXT NOT NULL);
            """)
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
            raise HRFailure("not_found", "HR policy unavailable")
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
                raise HRFailure("not_found", "Employee not found")
            result = dict(crow)
        else:
            raise HRFailure("not_found", "Employee not found")
        return {k: v for k, v in result.items() if k not in {"salary", "payroll"}}

    def verify_identity(self, identity):
        who = identity_dict(identity)
        try:
            employee = self.employee(who["user_id"])
        except HRFailure as exc:
            raise HRFailure("policy_denied", "Unknown trusted identity") from exc
        if employee["status"] != "active" or any(who[k] != employee[k] for k in ["department", "role", "branch"]):
            raise HRFailure("policy_denied", "Identity does not match the trusted employee record")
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
            raise HRFailure("policy_denied", "Employee scope denied")
        return who

    def authorize_branch(self, identity, branch):
        who = self.verify_identity(identity)
        if self.hr_admin(who):
            return who
        if who["role"] in get_engine().branch_scoped_roles and who["branch"] == branch:
            return who
        raise HRFailure("policy_denied", "Branch scope denied")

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

    def create_employee(self, identity, name, department, role, branch, joined_date=None, manager_id=None):
        """Thêm hồ sơ nhân viên mới (dữ liệu hư cấu). Chỉ quản lý nhân sự hoặc giám đốc."""
        who = self.verify_identity(identity)
        if not self.hr_admin(who):
            raise HRFailure("policy_denied", "Only HR managers or directors can create employees")
        name = " ".join(str(name or "").split())
        if not 2 <= len(name) <= 80:
            raise HRFailure("validation_failed", "Employee name must be 2-80 characters")
        if department not in self.DEPARTMENTS:
            raise HRFailure("validation_failed", "Unknown department")
        if role not in self.ROLES:
            raise HRFailure("validation_failed", "Role must be staff, manager or driver")
        if role == "driver" and (department != "ops" or branch != "kho_go_vap"):
            raise HRFailure("validation_failed", "Drivers must belong to ops at kho_go_vap")
        if branch not in self.BRANCHES:
            raise HRFailure("validation_failed", "Unknown branch")
        try:
            joined = date.fromisoformat(joined_date) if joined_date else datetime.now(UTC).date()
        except (TypeError, ValueError) as exc:
            raise HRFailure("validation_failed", "joined_date must be YYYY-MM-DD") from exc
        if manager_id:
            manager = self.employee(manager_id)
            if manager.get("role") not in ("manager", "director") or manager.get("status") != "active":
                raise HRFailure("validation_failed", "manager_id must be an active manager")
        with self.connect() as db:
            duplicate = any(
                json.loads(r[0]).get("name") == name and json.loads(r[0]).get("branch") == branch
                for r in db.execute("SELECT payload FROM employees")
            )
            if duplicate:
                raise HRFailure("validation_failed", "An employee with this name already exists in that branch")
            approver = self._hr_approver(db, who["user_id"])
            request = {
                "name": name,
                "department": department,
                "role": role,
                "branch": branch,
                "manager_id": manager_id or None,
                "joined_date": joined.isoformat(),
            }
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
        # Chưa ghi hồ sơ: chờ người duyệt (giám đốc) chấp thuận, xem decide_employee_request.
        return {
            "status": "pending_approval",
            "request_id": request_id,
            "approver_user_id": approver,
            "name": name,
            "branch": branch,
        }

    def _hr_approver(self, db, requester_id):
        rows = db.execute("SELECT payload FROM employees ORDER BY employee_id").fetchall()
        for row in rows:
            emp = json.loads(row[0])
            if emp.get("role") == "director" and emp.get("status") == "active" and emp["employee_id"] != requester_id:
                return emp["employee_id"]
        raise HRFailure("validation_failed", "No active director is available to approve this request")

    def employee_requests(self, identity, status="pending_approval"):
        """Yêu cầu tạo nhân viên liên quan người gọi (là người duyệt hoặc người gửi)."""
        who = self.verify_identity(identity)
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM employee_requests WHERE (approver_user_id=? OR requested_by=?) ORDER BY created_at",
                (who["user_id"], who["user_id"]),
            ).fetchall()
        items = []
        for row in rows:
            if status is not None and row["status"] != status:
                continue
            items.append(
                {
                    "approval_id": row["request_id"],
                    "kind": "employee_request",
                    "status": row["status"],
                    "requested_by": row["requested_by"],
                    "approver_user_id": row["approver_user_id"],
                    "created_at": row["created_at"],
                    "payload": json.loads(row["payload"]),
                    "title": _employee_title(json.loads(row["payload"])),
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
            raise HRFailure("validation_failed", "Unsupported decision")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM employee_requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                raise HRFailure("not_found", "Employee request not found")
            if row["approver_user_id"] != who["user_id"]:
                raise HRFailure("policy_denied", "Only the designated director can decide")
            if row["status"] != "pending_approval":
                if row["status"] == decision:
                    return {"request_id": request_id, "status": row["status"]}
                raise HRFailure("validation_failed", "Request has already been decided")
            if decision == "rejected":
                db.execute(
                    "UPDATE employee_requests SET status='rejected',decided_at=?,decision_note=? WHERE request_id=?",
                    (datetime.now(UTC).isoformat(), note[:1000], request_id),
                )
                return {"request_id": request_id, "status": "rejected"}
            fields = json.loads(row["payload"])
            record = self._insert_employee(db, fields, who, row["requested_by"])
            db.execute(
                "UPDATE employee_requests SET status='approved',decided_at=?,decision_note=? WHERE request_id=?",
                (datetime.now(UTC).isoformat(), note[:1000], request_id),
            )
        public = {k: v for k, v in record.items() if k not in ("created_by", "status")}
        return {"request_id": request_id, "status": "approved", "employee_status": record["status"], **public}

    def _insert_employee(self, db, fields, who, created_by):
        # Kiểm lại trùng trong cùng transaction duyệt: hai phiếu cùng tên/chi nhánh có thể cùng đang chờ.
        if any(
            json.loads(r[0]).get("name") == fields["name"] and json.loads(r[0]).get("branch") == fields["branch"]
            for r in db.execute("SELECT payload FROM employees")
        ):
            raise HRFailure("validation_failed", "An employee with this name already exists in that branch")
        joined = date.fromisoformat(fields["joined_date"])
        numbers = [
            int(r[0][4:])
            for r in db.execute("SELECT employee_id FROM employees WHERE employee_id LIKE 'emp_%'")
            if r[0][4:].isdigit()
        ]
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
        try:
            db.execute("INSERT INTO employees VALUES (?,?)", (employee_id, canonical(record)))
        except sqlite3.IntegrityError as exc:
            raise HRFailure("conflict", "Mã nhân viên vừa bị trùng, vui lòng thử lại") from exc
        # Phép năm tính theo tháng còn lại của năm vào làm (14 ngày/năm).
        days = max(1, round(self.ANNUAL_DAYS * (13 - joined.month) / 12))
        db.execute(
            "INSERT INTO balances(employee_id,year,annual_days) VALUES (?,?,?)",
            (employee_id, joined.year, str(days)),
        )
        return record | {"annual_days": days}

    def balances(self, employee_id, year):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM balances WHERE employee_id=? AND year=?",
                (employee_id, year),
            ).fetchone()
        if row is not None:
            return dict(row)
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
        raise HRFailure("not_found", "Leave balance unavailable for that year")

    @staticmethod
    def validate_dates(date_from, date_to):
        try:
            start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
            if start > end:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise HRFailure("validation_failed", "Invalid date range") from exc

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
        return {"observed_at": observed, "records": [json.loads(r[0]) for r in rows]}

    def context_version(self, employee_id, date_from, date_to):
        employee = self.employee(employee_id)
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        balances = [self.balances(employee_id, year) for year in range(start.year, end.year + 1)]
        return digest(
            {
                "employee": employee,
                "balances": balances,
                "shifts": self.shifts(employee["branch"], date_from, date_to, employee_id),
                "policy": self.policy,
            }
        )

    @staticmethod
    def approval_row(row):
        if row is None:
            raise HRFailure("not_found", "Approval not found")
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        result["kind"] = "leave_request"
        result["title"] = "Đơn nghỉ phép cần quản lý xem xét"
        return result

    def get_approval(self, approval_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        return self.approval_row(row)

    def create_approval(self, run_id, identity, decision):
        who = self.authorize_employee(identity, decision["employee_id"])
        if who["user_id"] != decision["employee_id"]:
            raise HRFailure("policy_denied", "Only the employee may submit their own leave request")
        if decision["recommendation"] == "needs_info":
            raise HRFailure(
                "validation_failed",
                "Missing information cannot be submitted for approval",
            )
        manager = self.employee(who["user_id"]).get("manager_id")
        if not manager:
            raise HRFailure("not_found", "No direct manager configured")
        self.employee(manager)
        payload = dict(decision)
        payload["context_version"] = payload.get("context_version") or self.context_version(
            who["user_id"], payload["date_from"], payload["date_to"]
        )
        now = datetime.now(UTC)
        ttl_hours = self.policy.get("approval_ttl_hours")
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or ttl_hours <= 0:
            raise HRFailure("validation_failed", "Approval lifetime is not configured")
        with self.connect() as db:
            existing = db.execute("SELECT * FROM approvals WHERE run_id=?", (run_id,)).fetchone()
            if existing:
                if existing["payload_hash"] != digest(payload) or existing["requested_by"] != who["user_id"]:
                    raise HRFailure(
                        "validation_failed",
                        "Run already has a different approval payload",
                    )
                return self.approval_row(existing)
            approval_id = "apr_" + uuid4().hex
            db.execute(
                "INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,?,?,?)",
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
            raise HRFailure("validation_failed", "Unsupported approval decision")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
            approval = self.approval_row(row)
            if approval["approver_user_id"] != who["user_id"]:
                raise HRFailure("policy_denied", "Only the designated direct manager can decide")
            if self.employee(approval["requested_by"]).get("manager_id") != who["user_id"]:
                raise HRFailure("policy_denied", "The designated manager is no longer responsible")
            if approval["payload_hash"] != digest(approval["payload"]):
                raise HRFailure("validation_failed", "Approval payload was changed")
            if approval["status"] != "pending_approval":
                if approval["status"] == decision:
                    return approval
                raise HRFailure("validation_failed", "Approval has already been decided")
            if datetime.fromisoformat(approval["expires_at"]) < datetime.now(UTC):
                db.execute(
                    "UPDATE approvals SET status='expired',decided_at=? WHERE approval_id=?",
                    (datetime.now(UTC).isoformat(), approval_id),
                )
                # Persist this terminal state before returning the guarded error;
                # rollback on the error must not turn expired back into pending.
                db.commit()
                raise HRFailure("validation_failed", "Approval expired")
            db.execute(
                "UPDATE approvals SET status=?,decided_at=?,decision_note=? WHERE approval_id=?",
                (decision, datetime.now(UTC).isoformat(), note[:1000], approval_id),
            )
        return self.get_approval(approval_id)

    def apply_leave(self, approval_id, identity):
        who = self.verify_identity(identity)
        has_company_balances = self._company_table_exists("leave_balance")
        with self.connect() as db:
            if has_company_balances:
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
                raise HRFailure("policy_denied", "Leave update scope denied")
            if approval["status"] != "approved":
                raise HRFailure("policy_denied", "A manager must approve before any HR update")
            if approval["payload_hash"] != digest(payload):
                raise HRFailure("validation_failed", "Approval payload was changed")
            existing = db.execute("SELECT * FROM leave_updates WHERE approval_id=?", (approval_id,)).fetchone()
            if existing:
                return {
                    "request_id": payload["request_id"],
                    "approval_id": approval_id,
                    "applied": True,
                    "already_applied": True,
                    "record_id": existing["record_id"],
                }
            if self.employee(approval["requested_by"]).get("manager_id") != approval["approver_user_id"]:
                raise HRFailure(
                    "policy_denied",
                    "Manager assignment changed; request approval again",
                )
            if payload.get("context_version") != self.context_version(
                payload["employee_id"], payload["date_from"], payload["date_to"]
            ):
                raise HRFailure(
                    "validation_failed",
                    "HR data changed; a new review and approval is required",
                )
            if payload["recommendation"] != "recommend_approve":
                raise HRFailure(
                    "validation_failed",
                    "This proposal is not eligible for an HR update",
                )
            # Recalculate from trusted shifts rather than trusting LLM quantities.
            policy = self.policy
            days = self.shifts(
                self.employee(payload["employee_id"])["branch"],
                payload["date_from"],
                payload["date_to"],
                payload["employee_id"],
            )
            fraction = Decimal(policy["sessions"][payload.get("session", "full_day")])
            yearly = {}
            for day in {s["work_date"] for s in days}:
                year = date.fromisoformat(day).year
                yearly[year] = yearly.get(year, Decimal(0)) + fraction
            if not yearly or sum(yearly.values()) != Decimal(payload["requested_days"]):
                raise HRFailure(
                    "validation_failed",
                    "Requested days do not match trusted shift data",
                )
            if policy["leave_types"][payload["leave_type"]]["deduct_balance"]:
                for year, amount in yearly.items():
                    row = db.execute(
                        "SELECT annual_days FROM balances WHERE employee_id=? AND year=?",
                        (payload["employee_id"], year),
                    ).fetchone()
                    if row is not None:
                        if Decimal(row[0]) < amount:
                            raise HRFailure(
                                "validation_failed",
                                "Leave balance changed or is insufficient",
                            )
                        db.execute(
                            "UPDATE balances SET annual_days=?,version=version+1 WHERE employee_id=? AND year=?",
                            (str(Decimal(row[0]) - amount), payload["employee_id"], year),
                        )
                        continue
                    if has_company_balances:
                        crow = db.execute(
                            "SELECT annual_leave_used, annual_leave_remaining FROM company.leave_balance "
                            "WHERE employee_id=? AND year=?",
                            (payload["employee_id"], year),
                        ).fetchone()
                        if crow is not None:
                            remaining = Decimal(str(crow["annual_leave_remaining"]))
                            if remaining < amount:
                                raise HRFailure(
                                    "validation_failed",
                                    "Leave balance changed or is insufficient",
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
                            continue
                    raise HRFailure(
                        "validation_failed",
                        "Leave balance changed or is insufficient",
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
                raise HRFailure("validation_failed", "This leave request was already applied") from exc
        return {
            "request_id": payload["request_id"],
            "approval_id": approval_id,
            "applied": True,
            "already_applied": False,
            "record_id": record_id,
        }
