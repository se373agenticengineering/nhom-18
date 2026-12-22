"""Dịch vụ phê duyệt hợp nhất cho API nội bộ (web & Telegram bot, contracts §5).

Hỗ trợ cả:
1. Workflow HR (`HRWorkflow`, lưu trong `var/uc03/hr.db` có checkpoint LangGraph để `Command(resume=...)`).
2. Bảng `approvals` dùng chung trong `var/approvals.db` (`scripts/seed.py`: `payment_request`,
   `leave_request`, `scheduled_job`, `supplier_bank_change`).

Mọi quyết định đều kiểm `approver_user_id == identity.user_id` tại server và ghi audit log.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from opsagent.core.schemas import Identity, now_vn
from opsagent.policy import audit

ROOT = Path(__file__).resolve().parents[3]


class HRWorkflowLike(Protocol):
    def approvals(self, identity: dict[str, Any] | Identity) -> list[dict[str, Any]]: ...

    def resume(
        self, identity: dict[str, Any] | Identity, approval_id: str, decision: str, note: str = ""
    ) -> dict[str, Any]: ...


class ApprovalDecisionBody(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class ApprovalServiceError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


ApprovalError = ApprovalServiceError


ResumeCallback = Callable[[dict[str, Any], Identity, str, str], Any]


def _default_approvals_db() -> Path:
    return Path(os.getenv("DB_DIR", ROOT / "var")) / "approvals.db"


class ApprovalService:
    """Đọc hàng đợi duyệt và xử lý quyết định duyệt/từ chối theo `Identity` đã xác thực."""

    def __init__(
        self,
        *,
        approvals_db: Path | str | None = None,
        db_path: Path | str | None = None,
        hr_workflow: HRWorkflowLike | None = None,
        on_resume: ResumeCallback | None = None,
        schedule_service: Any = None,
        audit_path: Path | str | None = None,
        marketing_calendar: Any = None,
    ) -> None:
        resolved_db = approvals_db if approvals_db is not None else db_path
        self._explicit_db = resolved_db is not None
        self.approvals_db = Path(resolved_db) if resolved_db is not None else _default_approvals_db()
        self.hr_workflow = hr_workflow
        self.on_resume = on_resume
        self.schedule_service = schedule_service
        self.marketing_calendar = marketing_calendar
        self.audit_path = Path(audit_path) if audit_path is not None else None

    def _db_path(self) -> Path:
        return self.approvals_db if self._explicit_db else _default_approvals_db()

    def _has_approvals_table(self, db_path: Path) -> bool:
        if not db_path.is_file():
            return False
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                row = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='approvals'").fetchone()
                return row is not None
        except sqlite3.Error:
            return False

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table: str = "approvals") -> set[str]:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    @staticmethod
    def _normalize_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        """Chuẩn hoá 1 dòng `approvals` từ schema `seed.py` (`payload_json`) hoặc `ApprovalStore` (`body`).

        Quy ước tin cậy:
        - Các cột định danh/phân quyền (`approver_user_id`, `requested_by`, `status`, `kind`) trên bảng
          luôn được ưu tiên giữ nguyên; tuyệt đối không đọc `approver_user_id` hay `requested_by` từ `payload_json`.
        - Cột `body` chỉ do `opsagent.scheduler.store.ApprovalStore` (UC-06) ghi phía server từ model
          `ApprovalRequest` đã kiểm duyệt; chỉ điền các trường ngoài cột của bảng khi không ghi đè cột sẵn có.
        """
        item = dict(row)
        raw_body = item.pop("body", None)
        has_payload_json = "payload_json" in item
        if isinstance(raw_body, str) and not has_payload_json:
            try:
                parsed_body = json.loads(raw_body)
            except json.JSONDecodeError:
                parsed_body = {}
            if isinstance(parsed_body, dict):
                for key in (
                    "title",
                    "run_id",
                    "kind",
                    "status",
                    "created_at",
                    "decided_at",
                    "decision_note",
                    "requested_by",
                    "approver_user_id",
                    "payload",
                ):
                    if key in parsed_body and (item.get(key) is None or item.get(key) == ""):
                        item[key] = parsed_body[key]
        raw_payload = item.get("payload")
        if raw_payload is None:
            raw_payload = item.pop("payload_json", "{}")
        if isinstance(raw_payload, str):
            try:
                item["payload"] = json.loads(raw_payload)
            except json.JSONDecodeError:
                item["payload"] = {}
        else:
            item["payload"] = dict(raw_payload or {})
        item.pop("payload_json", None)
        return item

    def _audit(
        self,
        *,
        run_id: str,
        user_id: str,
        kind: str,
        decision: str,
        reason: str,
    ) -> None:
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent=None,
                tool=f"approval:{kind}",
                resource=f"approval.{kind}",
                action="decide",
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            pass

    def _employee_names(self) -> dict[str, str]:
        """Đọc ánh xạ `employee_id -> name` (chỉ tên, không đọc trường lương/bí mật) để hiển thị UI."""
        names: dict[str, str] = {}
        hr_db = self._db_path().parent / "hr.db"
        if hr_db.is_file():
            try:
                with closing(sqlite3.connect(hr_db, timeout=10)) as conn:
                    for eid, name in conn.execute("SELECT employee_id, name FROM employees").fetchall():
                        if eid and name:
                            names[str(eid)] = str(name)
            except sqlite3.Error:
                pass
        repo = getattr(self.hr_workflow, "repository", None)
        if repo is not None and hasattr(repo, "connect"):
            try:
                with repo.connect() as conn:
                    for row in conn.execute("SELECT employee_id, payload FROM employees").fetchall():
                        eid = str(row["employee_id"] if hasattr(row, "keys") else row[0])
                        if eid in names:
                            continue
                        raw_payload = row["payload"] if hasattr(row, "keys") else row[1]
                        data = json.loads(raw_payload) if isinstance(raw_payload, str) else {}
                        if isinstance(data, dict) and data.get("name"):
                            names[eid] = str(data["name"])
            except Exception:  # noqa: BLE001
                pass
        return names

    def _enrich_people(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return items
        names = self._employee_names()
        for item in items:
            approver_id = str(item.get("approver_user_id") or "")
            requester_id = str(item.get("requested_by") or "")
            if approver_id:
                item.setdefault("approver_name", names.get(approver_id, ""))
            if requester_id:
                item.setdefault("requested_by_name", names.get(requester_id, ""))
        return items

    def list_approvals(
        self,
        identity: Identity,
        *,
        status: str | None = "pending_approval",
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        """Trả danh sách yêu cầu duyệt liên quan tới người gọi (`approver_user_id` hoặc `requested_by`)."""
        seen: dict[str, dict[str, Any]] = {}
        if self.hr_workflow is not None:
            try:
                hr_items = self.hr_workflow.approvals(identity.model_dump())
            except Exception as exc:  # noqa: BLE001
                err_code = getattr(getattr(exc, "info", None), "code", None)
                if err_code == "policy_denied":
                    hr_items = []
                else:
                    raise ApprovalServiceError("internal", str(exc), 500) from exc
            for raw in hr_items:
                item = dict(raw)
                if (status is None or item.get("status") == status) and (kind is None or item.get("kind") == kind):
                    seen[item["approval_id"]] = item
            repo = getattr(self.hr_workflow, "repository", None)
            if repo is not None and hasattr(repo, "employee_requests") and kind in (None, "employee_request"):
                try:
                    for item in repo.employee_requests(identity.model_dump(), status=status):
                        seen[item["approval_id"]] = item
                except Exception:  # noqa: BLE001 - lỗi đọc yêu cầu nhân viên không làm sập hàng đợi
                    pass

        db_path = self._db_path()
        if self._has_approvals_table(db_path):
            with closing(sqlite3.connect(db_path, timeout=10)) as conn:
                conn.row_factory = sqlite3.Row
                cols = self._table_columns(conn, "approvals")
                if "approver_user_id" in cols and "requested_by" in cols:
                    query = "SELECT * FROM approvals WHERE (approver_user_id = ? OR requested_by = ?)"
                    params: list[Any] = [identity.user_id, identity.user_id]
                    if status is not None and "status" in cols:
                        query += " AND status = ?"
                        params.append(status)
                    if kind is not None and "kind" in cols:
                        query += " AND kind = ?"
                        params.append(kind)
                    if "created_at" in cols:
                        query += " ORDER BY created_at"
                    rows = conn.execute(query, params).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM approvals").fetchall()
                for row in rows:
                    item = self._normalize_row(row)
                    if identity.user_id not in {item.get("approver_user_id"), item.get("requested_by")}:
                        continue
                    if status is not None and item.get("status") != status:
                        continue
                    if kind is not None and item.get("kind") != kind:
                        continue
                    seen.setdefault(item["approval_id"], item)

        items = sorted((self._with_transfer(x) for x in seen.values()), key=lambda x: str(x.get("created_at", "")))
        return self._enrich_people(items)

    def get_approval(self, identity: Identity, approval_id: str) -> dict[str, Any]:
        """Lấy chi tiết 1 `ApprovalRequest`; chỉ người yêu cầu, người duyệt hoặc director xem được."""
        found = self._find_raw(identity, approval_id)
        if found is None:
            raise ApprovalServiceError("not_found", f"Không tìm thấy yêu cầu duyệt {approval_id}.", 404)
        allowed_users = {found.get("approver_user_id"), found.get("requested_by")}
        if identity.user_id not in allowed_users and identity.role not in {"director", "admin"}:
            raise ApprovalServiceError("policy_denied", "Bạn không có quyền xem yêu cầu duyệt này.", 403)
        return self._enrich_people([self._with_transfer(found)])[0]

    def _with_transfer(self, item):
        if item.get("kind") == "stock_request":
            db = self._db_path().parent / "inventory.db"
            if db.is_file():
                with closing(sqlite3.connect(db)) as conn:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        "SELECT * FROM stock_requests WHERE approval_id=?", (item["approval_id"],)
                    ).fetchone()
                    if row:
                        item = {**item, "payload": {**item.get("payload", {}), **dict(row)}}
        return item

    def _find_raw(self, identity: Identity, approval_id: str) -> dict[str, Any] | None:
        if self.hr_workflow is not None:
            repo = getattr(self.hr_workflow, "repository", None)
            if repo is not None and hasattr(repo, "get_approval"):
                try:
                    return dict(repo.get_approval(approval_id))
                except Exception:  # noqa: BLE001
                    pass
            else:
                for item in self.hr_workflow.approvals(identity.model_dump()):
                    if item.get("approval_id") == approval_id:
                        return dict(item)

        db_path = self._db_path()
        if self._has_approvals_table(db_path):
            with closing(sqlite3.connect(db_path, timeout=10)) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
                if row is not None:
                    return self._normalize_row(row)
        return None

    def decide(
        self,
        identity: Identity,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        note: str = "",
    ) -> dict[str, Any]:
        """Xác thực `approver_user_id == identity.user_id`, cập nhật trạng thái và kích hoạt resume.

        Quyết định duyệt luôn do người bấm (web hoặc Telegram), nên audit ghi `via = manual`.
        """
        with audit.via_context("manual"):
            return self._decide(identity, approval_id, decision, note)

    def _decide(
        self,
        identity: Identity,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        note: str = "",
    ) -> dict[str, Any]:
        if self.hr_workflow is not None:
            repo = getattr(self.hr_workflow, "repository", None)
            if repo is not None and hasattr(repo, "has_employee_request") and repo.has_employee_request(approval_id):
                try:
                    result = repo.decide_employee_request(identity.model_dump(), approval_id, decision, note)
                except Exception as exc:  # noqa: BLE001 - map lỗi nghiệp vụ HR sang lỗi API
                    info = getattr(exc, "info", None)
                    code = getattr(info, "code", "internal")
                    status = {"policy_denied": 403, "not_found": 404, "validation_failed": 422}.get(code, 409)
                    self._audit(
                        run_id=approval_id,
                        user_id=identity.user_id,
                        kind="employee_request",
                        decision="deny",
                        reason=code,
                    )
                    raise ApprovalServiceError(code, getattr(info, "message", str(exc)), status) from exc
                self._audit(
                    run_id=approval_id,
                    user_id=identity.user_id,
                    kind="employee_request",
                    decision="allow",
                    reason=decision,
                )
                return {"approval": result, "workflow_result": result, "transitioned": True}
            hr_owns = False
            if repo is not None and hasattr(repo, "get_approval"):
                try:
                    existing = repo.get_approval(approval_id)
                    hr_owns = True
                except Exception:  # noqa: BLE001
                    existing = None
                    hr_owns = False
            if hr_owns:
                prev_status = existing.get("status") if isinstance(existing, dict) else None
                res = self.hr_workflow.resume(identity.model_dump(), approval_id, decision, note)
                if res.get("error"):
                    err = res["error"]
                    code = err.get("code", "internal")
                    status = {"policy_denied": 403, "not_found": 404, "validation_failed": 422}.get(code, 409)
                    raise ApprovalServiceError(code, err.get("message", "Không thể xử lý yêu cầu duyệt."), status)
                approval = repo.get_approval(approval_id)
                return {
                    "approval": approval,
                    "workflow_result": res,
                    "transitioned": prev_status == "pending_approval",
                }

        db_path = self._db_path()
        if not self._has_approvals_table(db_path):
            raise ApprovalServiceError("not_found", f"Không tìm thấy yêu cầu duyệt {approval_id}.", 404)

        with closing(sqlite3.connect(db_path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            inventory_db = db_path.parent / "inventory.db"
            preliminary = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            preliminary_kind = self._normalize_row(preliminary).get("kind") if preliminary is not None else None
            if preliminary_kind == "stock_request" and inventory_db.is_file():
                conn.execute("ATTACH DATABASE ? AS inv_db", (str(inventory_db),))
                for schema in ("main", "inv_db"):
                    if conn.execute(f"PRAGMA {schema}.journal_mode=DELETE").fetchone()[0] != "delete":
                        raise ApprovalServiceError("tool_error", "Không thể mở giao dịch duyệt nguyên tử.", 503)
            ledger_db = db_path.parent / "ledger.db"
            if preliminary_kind == "payment_request" and decision == "approved" and ledger_db.is_file():
                conn.execute("ATTACH DATABASE ? AS pay_ledger", (str(ledger_db),))
            if preliminary_kind == "sales_quote":
                hr_db = db_path.parent / "hr.db"
                if not hr_db.is_file():
                    raise ApprovalServiceError("policy_denied", "Không tìm thấy danh bạ người duyệt.", 403)
                conn.execute("ATTACH DATABASE ? AS sales_hr", (str(hr_db),))
            conn.execute("BEGIN IMMEDIATE")
            cols = self._table_columns(conn)
            row = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            if row is None:
                conn.rollback()
                raise ApprovalServiceError("not_found", f"Không tìm thấy yêu cầu duyệt {approval_id}.", 404)
            approval = self._normalize_row(row)
            kind = approval.get("kind", "unknown")
            if kind != preliminary_kind:
                raise ApprovalServiceError("validation_failed", "Yêu cầu duyệt đã thay đổi; hãy thử lại.")
            run_id = approval.get("run_id", "")

            if (
                kind in {"payment_request", "scheduled_job", "stock_request", "marketing_content_plan", "sales_quote"}
                and approval.get("requested_by") == identity.user_id
            ):
                conn.rollback()
                self._audit(
                    run_id=run_id,
                    user_id=identity.user_id,
                    kind=kind,
                    decision="deny",
                    reason="self_approval_denied",
                )
                raise ApprovalServiceError(
                    "policy_denied",
                    "Người tạo yêu cầu không được tự duyệt yêu cầu của chính mình (self_approval_denied).",
                    403,
                )

            if kind == "sales_quote":
                active_manager = conn.execute(
                    "SELECT 1 FROM sales_hr.employees WHERE employee_id=? AND department='sales' "
                    "AND role='manager' AND status='active'",
                    (identity.user_id,),
                ).fetchone()
                # Giám đốc duyệt thay khi người lập là trưởng phòng Sales duy nhất (T10).
                active_director = conn.execute(
                    "SELECT 1 FROM sales_hr.employees WHERE employee_id=? AND role='director' AND status='active'",
                    (identity.user_id,),
                ).fetchone()
                is_sales_manager = identity.department == "sales" and identity.role == "manager" and active_manager
                is_director = identity.role == "director" and active_director
                if not (is_sales_manager or is_director):
                    conn.rollback()
                    self._audit(
                        run_id=run_id,
                        user_id=identity.user_id,
                        kind=kind,
                        decision="deny",
                        reason="sales_manager_required",
                    )
                    raise ApprovalServiceError(
                        "policy_denied", "Chỉ trưởng phòng Sales hoặc giám đốc được duyệt chiết khấu.", 403
                    )

            if approval.get("approver_user_id") != identity.user_id:
                conn.rollback()
                self._audit(
                    run_id=run_id,
                    user_id=identity.user_id,
                    kind=kind,
                    decision="deny",
                    reason="not_designated_approver",
                )
                raise ApprovalServiceError(
                    "policy_denied",
                    "Chỉ người duyệt được chỉ định mới có quyền quyết định yêu cầu này.",
                    403,
                )

            if kind == "marketing_content_plan" and (identity.department != "marketing" or identity.role != "manager"):
                conn.rollback()
                self._audit(
                    run_id=run_id,
                    user_id=identity.user_id,
                    kind=kind,
                    decision="deny",
                    reason="not_marketing_manager",
                )
                raise ApprovalServiceError("policy_denied", "Chỉ trưởng phòng Tiếp thị được quyết định phiếu này.", 403)

            if kind == "marketing_content_plan" and identity.channel != "web":
                conn.rollback()
                self._audit(
                    run_id=run_id,
                    user_id=identity.user_id,
                    kind=kind,
                    decision="deny",
                    reason="marketing_review_requires_web",
                )
                raise ApprovalServiceError(
                    "policy_denied", "Hãy mở Lịch Marketing trên Web để xem bản nháp và quyết định.", 403
                )

            if approval["status"] != "pending_approval":
                conn.rollback()
                if approval["status"] == decision:
                    return {"approval": approval, "workflow_result": None, "transitioned": False}
                raise ApprovalServiceError(
                    "validation_failed",
                    f"Yêu cầu duyệt đã ở trạng thái '{approval['status']}'.",
                    409,
                )

            if kind == "marketing_content_plan":
                from opsagent.marketing.plans import current_marketing_manager

                if current_marketing_manager(db_path) != identity.user_id:
                    conn.rollback()
                    self._audit(
                        run_id=run_id,
                        user_id=identity.user_id,
                        kind=kind,
                        decision="deny",
                        reason="not_current_marketing_manager",
                    )
                    raise ApprovalServiceError(
                        "policy_denied", "Người gửi cần chuyển phiếu sang trưởng phòng Tiếp thị hiện tại.", 403
                    )

            if kind == "payment_request" and decision == "approved" and ledger_db.is_file():
                # C1: kiểm lại lúc duyệt, tổng các phiếu đã duyệt của PO cộng phiếu này không vượt giá trị PO.
                from opsagent.finance.ledger import po_payment_overrun

                pay = conn.execute(
                    "SELECT po_no, amount FROM pay_ledger.payment_requests WHERE approval_id = ?", (approval_id,)
                ).fetchone()
                over = (
                    po_payment_overrun(
                        conn,
                        pay["po_no"],
                        pay["amount"],
                        approvals_schema="main",
                        ledger_schema="pay_ledger",
                        statuses=("approved",),
                        exclude_approval=approval_id,
                    )
                    if pay is not None
                    else None
                )
                if over is not None:
                    conn.rollback()
                    self._audit(
                        run_id=run_id, user_id=identity.user_id, kind=kind, decision="deny", reason="po_amount_exceeded"
                    )
                    raise ApprovalServiceError("validation_failed", over, 422)

            decided_at = now_vn().isoformat(timespec="seconds")
            if kind == "supplier_bank_change" and not note.strip():
                raise ApprovalServiceError("validation_failed", "Hãy ghi kết quả kiểm tra cảnh báo.", 422)
            clean_note = note[:1000]
            cols = self._table_columns(conn, "approvals")
            if "decided_at" in cols and "decision_note" in cols:
                conn.execute(
                    "UPDATE approvals SET status = ?, decided_at = ?, decision_note = ? WHERE approval_id = ?",
                    (decision, decided_at, clean_note, approval_id),
                )
            elif "body" in cols:
                updated_body = {
                    **approval,
                    "status": decision,
                    "decided_at": decided_at,
                    "decision_note": clean_note,
                }
                conn.execute(
                    "UPDATE approvals SET status = ?, body = ? WHERE approval_id = ?",
                    (decision, json.dumps(updated_body, ensure_ascii=False, default=str), approval_id),
                )
            else:
                conn.execute(
                    "UPDATE approvals SET status = ? WHERE approval_id = ?",
                    (decision, approval_id),
                )
            if kind == "stock_request":
                from opsagent.stock_transfers import TransferError, apply_decision, migrate

                if not inventory_db.is_file():
                    raise ApprovalServiceError("tool_error", "Không tìm thấy kho dữ liệu chuyển hàng.", 503)
                try:
                    migrate(conn, "inv_db")
                    apply_decision(conn, approval_id, decision, identity.user_id, "inv_db")
                except TransferError as exc:
                    raise ApprovalServiceError(exc.code, str(exc)) from exc
            updated = conn.execute("SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)).fetchone()
            conn.commit()

        final_approval = self._normalize_row(updated)
        self._audit(
            run_id=run_id,
            user_id=identity.user_id,
            kind=kind,
            decision="allow",
            reason=decision,
        )
        resume_result = None
        if kind == "scheduled_job" and self.schedule_service is not None:
            job = self.schedule_service.approve_job(final_approval["approval_id"], decision)
            resume_result = {"job": job.model_dump(mode="json") if job is not None else None}
        if kind == "marketing_content_plan" and decision == "approved":
            from opsagent.marketing.plans import MarketingPlanError, MarketingPlans

            try:
                resume_result = MarketingPlans(db_path).sync(identity, approval_id, calendar=self.marketing_calendar)
            except (MarketingPlanError, sqlite3.Error, ValueError):
                resume_result = {"calendar_status": "sync_failed", "calendar_error": "Chưa thể ghi lịch. Hãy thử lại."}
        if self.on_resume is not None:
            cb_result = self.on_resume(final_approval, identity, decision, note)
            if cb_result is not None:
                resume_result = cb_result
        return {"approval": final_approval, "workflow_result": resume_result, "transitioned": True}
