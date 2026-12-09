"""SQLite-backed fictional HR data with guarded approval transactions."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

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


class HRRepository:
    def __init__(self, db_path, fixture_dir):
        self.db_path = Path(db_path)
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

    def sync_company_data(self, company_dir: Path):
        """Bổ sung nhân viên, quỹ phép, ca làm và chấm công từ data/company nếu chưa có."""
        company_dir = Path(company_dir)
        if not company_dir.is_dir():
            return

        def read_json(name):
            path = company_dir / name
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for employee in read_json("employees.json"):
                db.execute(
                    "INSERT OR IGNORE INTO employees VALUES (?,?)",
                    (employee["employee_id"], canonical(employee)),
                )
            for balance in read_json("leave_balance.json"):
                remaining = balance.get("annual_leave_remaining", balance.get("annual_days", 0))
                db.execute(
                    "INSERT OR IGNORE INTO balances(employee_id,year,annual_days) VALUES (?,?,?)",
                    (balance["employee_id"], balance["year"], str(remaining)),
                )
            shift_by_emp_date = {}
            for shift in read_json("shifts.json"):
                work_date = shift["shift_date"]
                normalized_shift = {
                    "shift_id": shift["shift_id"],
                    "employee_id": shift["employee_id"],
                    "branch": shift["branch"],
                    "work_date": work_date,
                    "starts_at": f"{work_date}T{shift['start_time']}:00+07:00",
                    "ends_at": f"{work_date}T{shift['end_time']}:00+07:00",
                    "break_minutes": 60,
                }
                shift_by_emp_date[(shift["employee_id"], work_date)] = shift["shift_id"]
                db.execute(
                    "INSERT OR IGNORE INTO shifts VALUES (?,?,?,?,?)",
                    (
                        shift["shift_id"],
                        shift["employee_id"],
                        shift["branch"],
                        work_date,
                        canonical(normalized_shift),
                    ),
                )
            for record in read_json("attendance.json"):
                work_date = record["work_date"]
                check_in = f"{work_date}T{record['check_in']}+07:00" if record.get("check_in") else None
                check_out = f"{work_date}T{record['check_out']}+07:00" if record.get("check_out") else None
                normalized_att = {
                    "attendance_id": record["attendance_id"],
                    "employee_id": record["employee_id"],
                    "branch": record["branch"],
                    "work_date": work_date,
                    "shift_id": shift_by_emp_date.get((record["employee_id"], work_date)),
                    "check_in": check_in,
                    "check_out": check_out,
                }
                db.execute(
                    "INSERT OR IGNORE INTO attendance VALUES (?,?,?,?,?)",
                    (
                        record["attendance_id"],
                        record["employee_id"],
                        record["branch"],
                        work_date,
                        canonical(normalized_att),
                    ),
                )

    @property
    def policy(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key='policy'").fetchone()
        if row is None:
            raise HRFailure("not_found", "HR policy unavailable")
        return json.loads(row[0])

    def employee(self, employee_id):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM employees WHERE employee_id=?", (employee_id,)).fetchone()
        if row is None:
            raise HRFailure("not_found", "Employee not found")
        result = json.loads(row[0])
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
        if not self.hr_admin(who) and who["branch"] != branch:
            raise HRFailure("policy_denied", "Branch scope denied")
        return who

    def balances(self, employee_id, year):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM balances WHERE employee_id=? AND year=?",
                (employee_id, year),
            ).fetchone()
        if row is None:
            raise HRFailure("not_found", "Leave balance unavailable for that year")
        return dict(row)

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
        return [json.loads(r[0]) for r in rows]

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
            req_from = payload.get("date_from")
            req_to = payload.get("date_to")
            if req_from and req_to:
                pending_rows = db.execute(
                    "SELECT * FROM approvals WHERE requested_by=? AND status='pending_approval'",
                    (who["user_id"],),
                ).fetchall()
                for prow in pending_rows:
                    if prow["expires_at"] and prow["expires_at"] <= now.isoformat():
                        continue
                    p_payload = self.approval_row(prow)["payload"]
                    p_from = p_payload.get("date_from")
                    p_to = p_payload.get("date_to")
                    if p_from and p_to and not (req_to < p_from or req_from > p_to):
                        raise HRFailure(
                            "validation_failed",
                            f"Đã có đơn nghỉ phép chờ duyệt trùng ngày ({p_from} → {p_to}, "
                            f"mã {prow['approval_id']}). Vui lòng chờ quản lý xử lý trước khi gửi lại.",
                        )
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
        with self.connect() as db:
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
                    if row is None or Decimal(row[0]) < amount:
                        raise HRFailure(
                            "validation_failed",
                            "Leave balance changed or is insufficient",
                        )
                    db.execute(
                        "UPDATE balances SET annual_days=?,version=version+1 WHERE employee_id=? AND year=?",
                        (str(Decimal(row[0]) - amount), payload["employee_id"], year),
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
