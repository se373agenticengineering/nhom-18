"""Lưu bản nháp Marketing và gắn phiên bản bất biến với quyết định duyệt."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from opsagent.core.schemas import Identity, now_vn
from opsagent.marketing.calendar import CalendarSyncError, GoogleCalendar
from opsagent.marketing.evaluator import ReviewedPlan
from opsagent.marketing.schemas import ContentPlan

APPROVAL_KIND = "marketing_content_plan"

_SELECT = """
SELECT p.*, a.status AS approval_status, a.approver_user_id, a.decision_note
FROM marketing_plans p LEFT JOIN approvals a ON a.approval_id = p.approval_id
"""


class MarketingPlanError(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def current_marketing_manager(approvals_db: Path) -> str | None:
    """Lấy người đang giữ chức trưởng phòng Tiếp thị từ danh bạ đang hoạt động."""
    hr_db = approvals_db.with_name("hr.db")
    if not hr_db.is_file():
        return None
    with closing(sqlite3.connect(hr_db)) as hr:
        manager = hr.execute("""
            SELECT e.employee_id FROM departments d JOIN employees e ON e.employee_id = d.manager_id
            WHERE d.department_id = 'marketing' AND e.department = 'marketing'
                AND e.role = 'manager' AND e.status = 'active'
        """).fetchone()
    return manager[0] if manager else None


class MarketingPlans:
    def __init__(self, approvals_db: Path):
        self.db = approvals_db

    def _connect(self) -> sqlite3.Connection:
        if not self.db.is_file():
            raise MarketingPlanError("Chưa có dữ liệu phê duyệt. Hãy khởi tạo dữ liệu demo.", 503)
        conn = sqlite3.connect(self.db, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS marketing_plans (
                plan_id TEXT PRIMARY KEY, owner TEXT NOT NULL, review_json TEXT NOT NULL,
                created_at TEXT NOT NULL, run_id TEXT NOT NULL, approval_id TEXT UNIQUE,
                calendar_id TEXT, calendar_status TEXT NOT NULL DEFAULT 'not_started', calendar_error TEXT
            )""")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    @staticmethod
    def _item(row: sqlite3.Row) -> dict:
        return {
            key: row[key]
            for key in (
                "plan_id",
                "owner",
                "created_at",
                "approval_id",
                "approval_status",
                "approver_user_id",
                "decision_note",
                "calendar_status",
                "calendar_error",
            )
        } | {"review": json.loads(row["review_json"])}

    def save(self, identity: Identity, review: ReviewedPlan, *, run_id: str) -> tuple[str, ReviewedPlan]:
        if review.draft is None:
            raise MarketingPlanError("Không có bản nháp để lưu.", 422)
        fingerprint = hashlib.sha256(f"{identity.user_id}:{run_id}".encode()).hexdigest()
        plan_id = "mkt_" + fingerprint[:32]
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """INSERT INTO marketing_plans (plan_id, owner, review_json, created_at, run_id) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(plan_id) DO NOTHING""",
                (plan_id, identity.user_id, review.model_dump_json(), now_vn().isoformat(), run_id),
            )
            saved = conn.execute("SELECT review_json FROM marketing_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        return plan_id, ReviewedPlan.model_validate_json(saved["review_json"])

    def list(self, identity: Identity, plan_id: str | None = None) -> list[dict]:
        manager = current_marketing_manager(self.db)
        is_current_manager = (
            identity.department == "marketing" and identity.role == "manager" and manager == identity.user_id
        )
        access = "p.owner = ? OR a.approver_user_id = ?"
        if is_current_manager:
            access += " OR (a.status = 'approved' AND p.calendar_status != 'synced')"
        if identity.role == "director":
            access += " OR a.approval_id IS NOT NULL"  # chỉ xem lịch đã trình; bản nháp riêng của nhân viên thì không
        scope = f" WHERE ({access})"
        params = [identity.user_id, identity.user_id]
        if plan_id:
            scope += " AND p.plan_id = ?"
            params.append(plan_id)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                _SELECT + scope + " ORDER BY p.created_at DESC LIMIT 50",
                params,
            ).fetchall()
        items = [self._item(row) for row in rows]
        pending = [
            item
            for item in items
            if item["owner"] == identity.user_id and item["approval_status"] == "pending_approval"
        ]
        if pending:
            for item in pending:
                item["can_reassign"] = bool(manager and manager not in {item["owner"], item["approver_user_id"]})
        for item in items:
            item["can_retry_sync"] = (
                is_current_manager
                and item["owner"] != identity.user_id
                and item["approval_status"] == "approved"
                and item["calendar_status"] != "synced"
            )
        return items

    def submit(self, identity: Identity, plan_id: str) -> str:
        hr_db = self.db.with_name("hr.db")
        if not hr_db.is_file():
            raise MarketingPlanError("Chưa có danh bạ để xác định trưởng phòng Tiếp thị.", 503)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_SELECT + " WHERE p.plan_id = ? AND p.owner = ?", (plan_id, identity.user_id)).fetchone()
            if row is None:
                raise MarketingPlanError("Không tìm thấy bản nháp của bạn.", 404)
            if row["approval_id"] and row["approval_status"] != "pending_approval":
                return row["approval_id"]
            manager = current_marketing_manager(self.db)
            if manager is None:
                raise MarketingPlanError("Chưa có trưởng phòng Tiếp thị đang hoạt động.", 409)
            if manager == identity.user_id:
                raise MarketingPlanError("Trưởng phòng không thể tự trình duyệt bản nháp của mình.", 403)
            if row["approval_id"]:
                if row["approver_user_id"] != manager:
                    conn.execute(
                        "UPDATE approvals SET approver_user_id = ? "
                        "WHERE approval_id = ? AND status = 'pending_approval'",
                        (manager, row["approval_id"]),
                    )
                return row["approval_id"]
            review = ReviewedPlan.model_validate_json(row["review_json"])
            if review.status != "ready_for_approval" or review.draft is None:
                raise MarketingPlanError("Bản nháp còn lỗi cần xử lý trước khi trình duyệt.", 409)
            approval_id = f"apr_mkt_{uuid4().hex}"
            draft = review.draft
            conn.execute(
                """INSERT INTO approvals (approval_id, run_id, kind, title, payload_json, requested_by,
                   approver_user_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_approval', ?)""",
                (
                    approval_id,
                    row["run_id"],
                    APPROVAL_KIND,
                    f"Lịch nội dung Marketing tháng {draft.month}",
                    json.dumps({"plan_id": plan_id, "month": draft.month, "post_count": len(draft.posts)}),
                    identity.user_id,
                    manager,
                    now_vn().isoformat(),
                ),
            )
            conn.execute("UPDATE marketing_plans SET approval_id = ? WHERE plan_id = ?", (approval_id, plan_id))
        return approval_id

    def sync(self, identity: Identity, approval_id: str, *, calendar: GoogleCalendar | None = None) -> dict:
        if identity.department != "marketing" or identity.role != "manager":
            raise MarketingPlanError("Chỉ trưởng phòng Tiếp thị được ghi lại lịch đã duyệt.", 403)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_SELECT + " WHERE p.approval_id = ?", (approval_id,)).fetchone()
            if (
                row is None
                or row["owner"] == identity.user_id
                or current_marketing_manager(self.db) != identity.user_id
                or (row["approval_status"] != "approved" and row["approver_user_id"] != identity.user_id)
            ):
                raise MarketingPlanError("Bạn không có quyền đồng bộ phiếu này.", 403)
            if row["approval_status"] != "approved":
                raise MarketingPlanError("Phiếu phải được duyệt trước khi ghi lịch.", 409)
            if row["calendar_status"] == "synced":
                return {"calendar_status": "synced", "calendar_error": None}
            try:
                destination = calendar if calendar is not None else GoogleCalendar.from_env()
                if row["calendar_id"] and row["calendar_id"] != destination.calendar_id:
                    raise CalendarSyncError("Lịch đích đã đổi. Hãy khôi phục ID lịch trước khi thử lại.")
            except CalendarSyncError as exc:
                return self._sync_result(conn, approval_id, "sync_failed", str(exc))
            conn.execute(
                "UPDATE marketing_plans SET calendar_id = ? WHERE approval_id = ?",
                (destination.calendar_id, approval_id),
            )

        # Google chạy sau khi quyết định duyệt đã commit và ngoài transaction SQLite.
        review = ReviewedPlan.model_validate_json(row["review_json"])
        plan: ContentPlan | None = review.draft
        if review.status != "ready_for_approval" or plan is None:
            raise MarketingPlanError("Không tìm thấy bản nháp đã qua kiểm tra.", 409)
        status, error = "synced", None
        try:
            destination.write(approval_id, plan)
        except CalendarSyncError as exc:
            status, error = "sync_failed", str(exc)
        with closing(self._connect()) as conn, conn:
            return self._sync_result(conn, approval_id, status, error)

    @staticmethod
    def _sync_result(conn: sqlite3.Connection, approval_id: str, status: str, error: str | None) -> dict:
        conn.execute(
            """UPDATE marketing_plans SET calendar_status = ?, calendar_error = ?
               WHERE approval_id = ? AND calendar_status != 'synced'""",
            (status, error, approval_id),
        )
        return dict(
            conn.execute(
                "SELECT calendar_status, calendar_error FROM marketing_plans WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        )
