"""`ActionExecutor`: chạy một action bằng `Identity` của người gọi.

Thứ tự: tra registry → kiểm tham số bắt buộc → policy tầng 1 (`check_dispatch`, có audit)
→ gọi tool (lớp tool tự kiểm tầng 2 và ghi audit) → chuẩn hoá thành `ActionResult`.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from opsagent.actions.registry import REGISTRY, ActionSpec
from opsagent.actions.schemas import ActionResult, Via, WriteOutcome
from opsagent.core.schemas import ErrorInfo, Identity, Subtask
from opsagent.graph.classify import current_time
from opsagent.policy import audit
from opsagent.policy.hooks import check_dispatch

DENIED_MESSAGE = "Bạn không có quyền thực hiện việc này."

# Mã lỗi do tool trả về mà chắc chắn chưa ghi gì (từ chối quyền, sai tham số, không tìm thấy).
_NOT_WRITTEN_CODES = {"policy_denied", "validation_failed", "not_found"}

INVOICE_DIR = Path(__file__).resolve().parents[3] / "data" / "invoices"


def _leave_form_error(inputs: dict[str, Any]) -> tuple[str, str] | None:
    """Ô form sai thì báo đúng ô đó; không được để lớp HR đoán lại từ câu chữ trong lý do."""
    dates = {}
    for key, label in (("date_from", "Ngày bắt đầu"), ("date_to", "Ngày kết thúc")):
        try:
            dates[key] = date.fromisoformat(str(inputs[key]))
        except ValueError:
            return key, f"{label} không hợp lệ (cần dạng YYYY-MM-DD)."
    if dates["date_from"] > dates["date_to"]:
        return "date_to", "Ngày kết thúc phải từ ngày bắt đầu trở đi."
    if inputs["leave_type"] not in ("annual", "unpaid"):
        return "leave_type", "Loại phép không hợp lệ."
    if inputs["session"] not in ("full_day", "morning", "afternoon"):
        return "session", "Buổi nghỉ không hợp lệ."
    return None


def _invoice_path(raw: Any) -> str:
    """Chỉ nhận tên tệp phẳng nằm trong `data/invoices`; không nhận đường dẫn, không lộ đường dẫn tuyệt đối."""
    name = str(raw or "").strip()
    flat = bool(name) and Path(name).name == name and name not in {".", ".."} and "/" not in name and "\\" not in name
    candidate = (INVOICE_DIR / name).resolve() if flat else None
    if candidate is None or not candidate.is_relative_to(INVOICE_DIR.resolve()):
        raise ValueError("Chỉ chấp nhận tên tệp hoá đơn trong thư mục hệ thống.")
    return str(candidate)


class ActionExecutor:
    """Gom các dịch vụ nghiệp vụ; dịch vụ nào chưa có thì action của nó trả lỗi `tool_error`."""

    def __init__(
        self,
        *,
        inventory: Any = None,
        ledger: Any = None,
        crm: Any = None,
        hr: Any = None,
        finance: Any = None,
        approvals: Any = None,
        cs: Any = None,
        policy_engine: Any = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.services = {
            "inventory": inventory,
            "ledger": ledger,
            "crm": crm,
            "hr": hr,
            "finance": finance,
            "approvals": approvals,
            "cs": cs,
        }
        self.policy_engine = policy_engine
        self.audit_path = audit_path

    # ------------------------------------------------------------------ public
    def allowed_actions(self, identity: Identity) -> list[str]:
        """Action người dùng được gọi theo policy tầng 1 (không ghi audit), dùng cho menu."""
        from opsagent.policy.engine import get_engine

        engine = self.policy_engine or get_engine()
        out = []
        for name in REGISTRY:
            mapping = engine.actions.get(name)
            if mapping is not None and engine.check(identity, mapping.resource, mapping.action).allowed:
                out.append(name)
        return out

    def run(
        self,
        identity: Identity,
        action: str,
        inputs: dict[str, Any] | None = None,
        *,
        via: Via = "manual",
        run_id: str | None = None,
    ) -> ActionResult:
        with audit.via_context(via):
            return self._run(identity, action, inputs, via=via, run_id=run_id)

    def _run(
        self,
        identity: Identity,
        action: str,
        inputs: dict[str, Any] | None,
        *,
        via: Via,
        run_id: str | None,
    ) -> ActionResult:
        rid = run_id or ("act_" if via == "manual" else "run_") + uuid4().hex[:12]
        inputs = dict(inputs or {})
        spec = REGISTRY.get(action)
        if spec is None:
            return self._fail(
                action, rid, via, "validation_failed", f"Không có thao tác {action}.", outcome="not_written"
            )
        if "identity" in inputs:
            return self._fail(
                action, rid, via, "validation_failed", "Không được gửi danh tính trong dữ liệu.", outcome="not_written"
            )
        for key in spec.required:
            if inputs.get(key) in (None, ""):
                return self._fail(
                    action, rid, via, "validation_failed", f"Thiếu {key}.", field=key, outcome="not_written"
                )

        if action == "hr.review_leave" and (problem := _leave_form_error(inputs)):
            field, message = problem
            return self._fail(action, rid, via, "validation_failed", message, field=field, outcome="not_written")

        subtask = Subtask(id="t1", department=spec.department, action=spec.action, inputs=inputs)
        try:
            decision = check_dispatch(
                identity, subtask, run_id=rid, engine=self.policy_engine, audit_path=self.audit_path
            )
            allowed = decision.allowed
        except Exception:  # noqa: BLE001 - lỗi kiểm quyền coi như từ chối (fail closed)
            allowed = False
        if not allowed:
            return self._fail(action, rid, via, "policy_denied", DENIED_MESSAGE, outcome="not_written")

        service = self.services.get(spec.service)
        if service is None:
            # Chưa gọi tool nào nên chắc chắn chưa ghi gì.
            return self._fail(action, rid, via, "tool_error", "Dịch vụ chưa sẵn sàng.", outcome="not_written")
        try:
            raw = self._call(spec, service, identity, inputs, rid)
        except Exception as exc:  # noqa: BLE001 - lỗi tool không được làm sập request
            # Ngoại lệ giữa lúc gọi tool: có thể đã ghi một phần, không thể khẳng định.
            return self._fail(action, rid, via, "tool_error", f"Lỗi khi thực hiện: {exc}", outcome="unknown")
        return self._normalize(spec, raw, rid, via)

    # ----------------------------------------------------------------- helpers
    def _call(self, spec: ActionSpec, service: Any, identity: Identity, inputs: dict[str, Any], rid: str) -> dict:
        kwargs = spec.map_inputs(inputs)
        if spec.service == "hr":
            today = current_time().date().isoformat()
            if spec.tool == "review":
                message = kwargs["message"]
                if kwargs.get("date_from"):
                    message += f"\nNgày bắt đầu: {kwargs['date_from']}"
                if kwargs.get("date_to"):
                    message += f"\nNgày kết thúc: {kwargs['date_to']}"
                leave_type = {"annual": "phép năm", "unpaid": "nghỉ không lương"}.get(kwargs.get("leave_type"))
                if leave_type:
                    message += f"\nLoại phép: {leave_type}"
                session = {"full_day": "cả ngày", "morning": "buổi sáng", "afternoon": "buổi chiều"}.get(
                    kwargs.get("session")
                )
                if session:
                    message += f"\nBuổi nghỉ: {session}"
                # Giá trị người dùng đã chọn trên form đi riêng: lý do có chữ "buổi sáng" không được đổi lựa chọn.
                fields = ("date_from", "date_to", "leave_type", "session")
                form = {key: kwargs[key] for key in fields if kwargs.get(key)}
                return service.review(
                    identity.model_dump(),
                    message,
                    current_time().isoformat(),  # thời điểm nộp do server ghi
                    run_id=rid,
                    request_approval=True,
                    **({"form": form} if form else {}),
                )
            if spec.tool == "attendance":
                return service.attendance(
                    identity.model_dump(),
                    kwargs.get("branch") or identity.branch,
                    kwargs.get("date_from") or today,
                    kwargs.get("date_to") or today,
                    run_id=rid,
                )
            if spec.tool == "get_leave_balance":
                kwargs.setdefault("employee_id", identity.user_id)
                kwargs.setdefault("year", current_time().year)
            if spec.tool == "get_shift_schedule":
                kwargs.setdefault("branch", identity.branch)
            return service.tools.call(spec.tool, identity.model_dump(), run_id=rid, **kwargs)
        if spec.service == "finance":
            return service.run(identity, _invoice_path(kwargs.pop("file_path")), run_id=rid, **kwargs)
        if spec.name == "finance.prepare_payment" and not kwargs.get("reason"):
            # Preserve the action's existing API default; chat drafts collect
            # the reason explicitly before reaching this point.
            kwargs["reason"] = "Đề nghị thanh toán"
        if spec.service == "approvals":
            raw_status = str(kwargs.get("status") or "").strip().lower()
            status_val: str | None = (
                None if raw_status in {"all", "tat_ca", "tất cả"} else (raw_status or "pending_approval")
            )
            if status_val in {"pending", "cho_duyet", "chờ duyệt"}:
                status_val = "pending_approval"
            kind_val = str(kwargs.get("kind") or "").strip() or None
            items = service.list_approvals(identity, status=status_val, kind=kind_val)
            return {"items": items, "count": len(items), "status": status_val or "all", "kind": kind_val}
        if spec.service == "cs":
            if spec.tool == "review_case":
                cid = str(kwargs.get("case_id") or "").strip()
                if cid:
                    found = service.get_case(cid)
                    if found is None:
                        return {
                            "error": {"code": "not_found", "message": "Không tìm thấy case CSKH.", "retryable": False}
                        }
                    return {"case": found.model_dump(), "summary": f"Case {found.case_id} ({found.status})."}
                cases = [c.model_dump() for c in service.list_cases()]
                return {"cases": cases, "count": len(cases), "summary": f"Có {len(cases)} case CSKH đang lưu."}
            if spec.tool == "reply_followup":
                res = service.reply_followup(identity, kwargs["case_id"], kwargs["message"], run_id=rid)
                return {**res.model_dump(), "summary": f"Đã soạn nháp cho case {res.case_id} (lượt {res.turn_no})."}
            if spec.tool == "triage_inbox" and kwargs.get("email_id"):
                from opsagent.cs.policy_catalog import to_email_message

                items = {it["email_id"]: it for it in service.read_inbox()}
                item = items.get(str(kwargs["email_id"]))
                if item is None:
                    return {"error": {"code": "not_found", "message": "Không tìm thấy email mẫu.", "retryable": False}}
                res = service.process_email(identity, to_email_message(item), run_id=rid)
                return {**res.model_dump(), "summary": f"Đã xử lý {item['email_id']} ({res.classification.category})."}
            from opsagent.core.schemas import now_vn
            from opsagent.cs.schemas import EmailMessage

            email = EmailMessage(
                email_id=f"mail_act_{rid}",
                thread_id=str(kwargs.get("case_id") or f"cs_act_{rid}"),
                sender_email=str(kwargs.get("sender_email") or "customer@example.com"),
                customer_id=kwargs.get("customer_id"),
                branch_hint=kwargs.get("branch"),
                subject=str(kwargs.get("subject") or "Yêu cầu CSKH"),
                body=str(kwargs.get("message") or ""),
                received_at=now_vn().isoformat(),
            )
            res = service.process_email(identity, email, run_id=rid, existing_case_id=kwargs.get("case_id"))
            return {**res.model_dump(), "summary": f"Case {res.case_id} ({res.classification.category}, bản nháp)."}
        if spec.service == "inventory" and "branch" not in kwargs and spec.tool != "list_below_min":
            kwargs["branch"] = identity.branch
        return service.call(spec.tool, identity, run_id=rid, **kwargs)

    def _normalize(self, spec: ActionSpec, raw: Any, rid: str, via: Via) -> ActionResult:
        raw = raw if isinstance(raw, dict) else {"value": raw}
        err = raw.get("error")
        if err:
            info = ErrorInfo(**err) if isinstance(err, dict) else ErrorInfo(code="tool_error", message=str(err))
            message = DENIED_MESSAGE if info.code == "policy_denied" else info.message
            return ActionResult(
                action=spec.name,
                status="failed",
                summary=message,
                error=ErrorInfo(code=info.code, message=message, retryable=info.retryable),
                run_id=rid,
                via=via,
                # Tool tự từ chối/kiểm tra tham số thì chưa ghi; các lỗi còn lại (tool_timeout, tool_error...) chưa rõ.
                outcome="not_written" if info.code in _NOT_WRITTEN_CODES else "unknown",
            )
        # workflow HR / finance bọc kết quả trong {"status", "output", "approval_id"}
        output = raw.get("output") if isinstance(raw.get("output"), dict) else raw
        approval_id = raw.get("approval_id") or output.get("approval_id")
        if spec.name == "hr.review_leave" and not approval_id:
            summary = spec.summarize(output)
            if not summary.startswith("Đơn chưa gửi:"):
                summary = "Đơn chưa được gửi tới người duyệt. " + summary
            return ActionResult(
                action=spec.name,
                status="failed",
                summary=summary,
                output=output,
                error=ErrorInfo(code="validation_failed", message=summary, retryable=False),
                run_id=rid,
                via=via,
                outcome="not_written",
            )
        status = "waiting_approval" if approval_id else "done"
        return ActionResult(
            action=spec.name,
            status=status,
            summary=spec.summarize(output),
            output=output,
            approval_id=approval_id,
            run_id=rid,
            via=via,
        )

    @staticmethod
    def _fail(
        action: str,
        rid: str,
        via: Via,
        code: str,
        message: str,
        field: str | None = None,
        outcome: WriteOutcome | None = None,
    ) -> ActionResult:
        return ActionResult(
            action=action,
            status="failed",
            summary=message,
            error=ErrorInfo(code=code, message=message),
            run_id=rid,
            via=via,
            field=field,
            outcome=outcome,
        )
