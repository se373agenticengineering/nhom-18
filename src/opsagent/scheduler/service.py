"""Tạo job theo lịch từ câu tự nhiên, có giới hạn và có người xác nhận (luồng A của spec UC-06 §3).

    parse_request → validate_job → (lịch dày: cần duyệt) → confirm_with_user → save_job

Nguyên tắc:
- **LLM không tự lưu được job.** Tool `schedule_job` chỉ kiểm tra, ghi bản nháp và trả câu đọc lại kèm
  `confirmation_id`. Lưu job là `confirm()`, do gateway/web gọi khi **chính chủ** bấm đồng ý; `confirm` không nằm
  trong allowlist của agent nên LLM không gọi được.
- Mọi giới hạn do **code** kiểm lại ở cả hai bước (cron, khoảng cách tối thiểu, số job mỗi người, người nhận nội bộ,
  job không tạo job). Khoảng cách dưới `min_interval_minutes` bị từ chối cứng, từ đó tới dưới 60 phút cần
  người duyệt và job ở `pending_approval` (chưa có lịch chạy) cho tới khi họ duyệt.
- Job chạy dưới `Identity` có `channel="scheduler"`; danh tính đó không bao giờ được tạo job (chặn đệ quy).
- Từ chối nào cũng có dòng audit `deny` kèm lý do; trace không ghi nội dung câu yêu cầu, chỉ độ dài và kết quả hiểu.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import ApprovalRequest, Identity, MetricType, ScheduledJob
from opsagent.core.tools import ToolRegistry
from opsagent.core.trace import Tracer
from opsagent.policy import audit
from opsagent.scheduler import cron as cronlib
from opsagent.scheduler.directory import Directory
from opsagent.scheduler.metrics import ReportAccess
from opsagent.scheduler.parser import parse_request
from opsagent.scheduler.runner import JobScheduler
from opsagent.scheduler.runs import JobRun, RunStore
from opsagent.scheduler.schemas import JobDraft, ScheduleLimits, ScheduleResult
from opsagent.scheduler.store import ApprovalStore, JobStore

log = logging.getLogger("opsagent.scheduler.service")

DEFAULT_DATA_DIR = Path("var")
CONFIRM_TTL = timedelta(hours=1)

METRIC_VN: dict[str, str] = {
    "revenue_by_branch": "doanh thu theo chi nhánh",
    "top_items": "món bán chạy",
    "stock_below_min": "tồn kho dưới mức tối thiểu",
    "staff_on_leave": "nhân viên nghỉ phép",
    "payables_due": "công nợ đến hạn",
}

REJECT_TEXT = {
    "job_creates_job": (
        "Báo cáo định kỳ không được tự tạo thêm báo cáo khác nên mình chưa lưu yêu cầu này. "
        "Bạn bỏ phần đó rồi gửi lại nhé."
    ),
    "interval_below_minimum": "Lịch này dày quá mức cho phép. Hai lần gửi phải cách nhau ít nhất {minimum} phút.",
    "max_jobs_per_user": "Bạn đã có đủ {maximum} job theo lịch. Hãy xoá hoặc tạm dừng bớt một job rồi tạo lại.",
    "recipient_not_internal": "Chỉ gửi được báo cáo cho nhân viên đang làm việc trong công ty.",
    "recipient_not_allowed": (
        "Người nhận không đủ quyền xem một số nhóm số liệu hoặc phạm vi chi nhánh trong báo cáo này."
    ),
    "invalid_cron": "Mình không hiểu lịch này. Bạn nói lại tần suất và giờ gửi giúp mình nhé.",
    "invalid_job": "Yêu cầu thiếu thông tin cần thiết nên mình không tạo job.",
    "no_approver": "Chưa có người duyệt cho lịch dày này nên mình không tạo job.",
    "owner_is_top_approver": (
        "Lịch dày hơn một lần mỗi giờ cần người khác duyệt, mà bạn đang là người duyệt cao nhất. "
        "Bạn hãy đặt lịch tối thiểu 60 phút một lần."
    ),
    "confirmation_not_found": "Không tìm thấy yêu cầu chờ xác nhận này (đã dùng, hết hạn hoặc không phải của bạn).",
    "confirmation_expired": "Yêu cầu đã chờ quá lâu, bạn vui lòng tạo lại lịch.",
    "declined_by_user": "Mình đã huỷ, không lưu lịch này.",
    "not_allowed": "Bạn không có quyền thao tác job này.",
    "awaiting_approval": "Job này đang chờ duyệt nên chưa thể tạm dừng hoặc tiếp tục. Hãy chờ người duyệt quyết định.",
    "job_not_found": "Không tìm thấy job này.",
    "approval_not_found": "Không tìm thấy phiếu duyệt này.",
    "not_approver": "Bạn không phải người duyệt phiếu này.",
    "already_decided": "Phiếu này đã được quyết định rồi.",
}

ASK_TEXT = {
    "schedule": (
        "Bạn muốn gửi báo cáo vào lúc nào? Ví dụ: 8 giờ sáng thứ Hai hằng tuần, hoặc 17:30 mỗi ngày. "
        'Mình chưa hỗ trợ lịch như "cuối tháng" hay "hai tuần một lần"; bạn chọn một ngày cố định giúp mình.'
    ),
    "recipients": 'Bạn muốn gửi báo cáo cho ai? Nói "cho tôi" hoặc nêu rõ nhân viên, trưởng phòng.',
    "metrics": "Bạn muốn báo cáo gồm những số liệu nào (doanh thu, tồn kho, nghỉ phép, công nợ…)?",
}

DESCRIPTION = (
    "Propose a recurring report job for the requesting user. Validates the schedule against the limits and returns a "
    "Vietnamese read-back plus a confirmation_id. Nothing is saved until the user confirms in the chat UI; you cannot "
    "confirm on the user's behalf. Cron uses 5 fields, 0 = Sunday, 1 = Monday."
)


class ScheduleService:
    def __init__(
        self,
        data_dir: Path | str = DEFAULT_DATA_DIR,
        *,
        directory: Directory | None = None,
        limits: ScheduleLimits | None = None,
        llm: BaseLLMClient | None = None,
        scheduler: JobScheduler | None = None,
        audit_path: Path | str | None = None,
        trace_root: Path | str | None = None,
        clock: Callable[[], datetime] | None = None,
        access: ReportAccess | None = None,
    ):
        data_dir = Path(data_dir)
        self.data_dir = data_dir
        self.store = JobStore(data_dir / "scheduler.db")
        self.runs = RunStore(data_dir / "scheduler.db")
        self.approvals = ApprovalStore(data_dir / "approvals.db")
        self.directory = directory or Directory.load()
        self.limits = limits or ScheduleLimits.load()
        self.access = access or ReportAccess.load()
        self.llm = llm
        self.scheduler = scheduler
        self.audit_path = Path(audit_path) if audit_path else None
        self.trace_root = Path(trace_root) if trace_root else None
        self.clock = clock or (lambda: datetime.now(cronlib.TZ))

    # ---- hạ tầng nhỏ ----------------------------------------------------------------------------------------

    def _tracer(self, identity: Identity, run_id: str) -> Tracer:
        return Tracer(
            run_id, root=self.trace_root, user_id=identity.user_id, role=identity.role, department=identity.department
        )

    def _audit(
        self,
        run_id: str,
        identity: Identity,
        decision: str,
        reason: str,
        *,
        tool: str = "schedule_job",
        resource: str = "scheduler.jobs",
        action: str = "write",
    ) -> None:
        audit.append(
            run_id=run_id,
            user_id=identity.user_id,
            agent="orchestrator",
            tool=tool,
            resource=resource,
            action=action,
            decision=decision,
            reason=reason,
            path=self.audit_path,
        )

    def _reject(self, identity: Identity, run_id: str, reason: str, **extra) -> ScheduleResult:
        self._audit(run_id, identity, "deny", reason)
        text = REJECT_TEXT[reason].format(
            minimum=self.limits.min_interval_minutes, maximum=self.limits.max_jobs_per_user
        )
        return ScheduleResult(outcome="rejected", reason=reason, message=text, run_id=run_id, **extra)

    def _approver_for(self, owner: Identity) -> str | None:
        """Người duyệt do chính sách xác định (giám đốc, rồi admin), không phải chính chủ job và không do LLM chọn."""
        for role in ("director", "admin"):
            people = [e for e in self.directory.find(role=role) if e.employee_id != owner.user_id]
            if people:
                return people[0].employee_id
        return None

    def _name(self, user_id: str) -> str:
        e = self.directory.get(user_id)
        return f"{e.name} ({user_id})" if e else user_id

    # ---- kiểm job (node validate_job) -----------------------------------------------------------------------

    def _check(
        self,
        identity: Identity,
        cron: str,
        recipients: list[str],
        metrics: list[MetricType],
        *,
        existing: bool = False,
    ) -> tuple[str | None, Literal["active", "pending_approval"]]:
        """(mã lý do từ chối hoặc None, trạng thái job). Toàn bộ bằng code, không tin kết quả của LLM.

        `existing=True` khi kiểm lại job đã lưu (resume): job đã nằm trong số đếm nên không tính lại giới hạn số job.
        """
        if identity.channel == "scheduler":
            return "job_creates_job", "active"
        try:
            cronlib.validate(cron)
        except cronlib.CronError:
            return "invalid_cron", "active"
        if not recipients or not metrics:
            return "invalid_job", "active"
        if any(not self.directory.is_active(r) for r in recipients):
            return "recipient_not_internal", "active"
        if not self._recipients_allowed(identity, recipients, metrics):
            return "recipient_not_allowed", "active"
        interval = cronlib.min_interval_minutes(cron)
        if interval < self.limits.min_interval_minutes:
            return "interval_below_minimum", "active"
        if not existing and self.store.count_for(identity.user_id) >= self.limits.max_jobs_per_user:
            return "max_jobs_per_user", "active"
        return None, ("pending_approval" if interval < self.limits.approval_below_minutes else "active")

    def _recipients_allowed(self, owner: Identity, recipients: list[str], metrics: list[MetricType]) -> bool:
        """Kiểm quyền xem từng nhóm số liệu và phạm vi chi nhánh cho người nhận khác chủ job (#144).

        Báo cáo chạy theo quyền chủ job (`SqliteSources.collect`), nên chủ job tự nhận sẽ bị lọc đúng quyền
        lúc chạy; người nhận khác chủ job không được nhận nhóm số liệu hay dữ liệu vượt chi nhánh của họ.
        """
        owner_branch = self.access.branch_filter(owner)
        owner_readable = [m for m in metrics if self.access.can_read(m, owner)]
        for rec_id in recipients:
            if rec_id == owner.user_id:
                continue
            emp = self.directory.get(rec_id)
            if emp is None or emp.status != "active":
                return False
            rec_ident = Identity(
                user_id=emp.employee_id,
                department=emp.department,
                role=emp.role,
                branch=emp.branch,
                channel=owner.channel,
                channel_user_id=emp.employee_id,
            )
            if any(not self.access.can_read(m, rec_ident) for m in owner_readable):
                return False
            rec_branch = self.access.branch_filter(rec_ident)
            if rec_branch is not None and owner_branch != rec_branch:
                return False
        return True

    def _readback(self, job: ScheduledJob, draft_extra: JobDraft | None, approver: str | None) -> str:
        metrics = (
            "đủ 5 nhóm số liệu" if len(job.metrics) == 5 else "số liệu: " + ", ".join(METRIC_VN[m] for m in job.metrics)
        )
        channel = "Telegram" if job.channel == "telegram" else "web"
        text = (
            f"{cronlib.describe(job.cron)}, gửi cho {', '.join(self._name(r) for r in job.recipients)}, "
            f"{metrics}, qua {channel}."
        )
        if draft_extra and "time" in draft_extra.assumed:
            text += " Bạn chưa nói giờ nên mình dùng giờ mặc định 08:00."
        if draft_extra and draft_extra.rejected_recipients:
            text += (
                f" Mình đã bỏ {', '.join(draft_extra.rejected_recipients)} vì chỉ gửi được cho nhân viên trong công ty."
            )
        if job.status == "pending_approval":
            text += f" Lịch này dày hơn một lần mỗi giờ nên cần {self._name(approver or '')} duyệt trước khi chạy."
        return text + " Bạn xác nhận lưu lịch này chứ?"

    # ---- luồng A: đề xuất ------------------------------------------------------------------------------------

    def propose(self, identity: Identity, message: str, *, run_id: str | None = None) -> ScheduleResult:
        """Bí danh rõ nghĩa của `request()` cho API tạo job 2 bước (`POST /api/jobs/propose`)."""
        return self.request(identity, message, run_id=run_id)

    def approve_job(
        self, approval_id: str, decision: Literal["approved", "rejected"] = "approved"
    ) -> ScheduledJob | None:
        """Đồng bộ trạng thái job khi phiếu `scheduled_job` đã được quyết định qua `ApprovalService`."""
        approval = self.approvals.get(approval_id)
        if approval is None or approval.kind != "scheduled_job":
            return None
        job_id = str(approval.payload.get("job_id") or "")
        if not job_id:
            return None
        if decision == "rejected":
            self.store.delete(job_id)
            if self.scheduler:
                self.scheduler.unregister(job_id)
            return None
        job = self.store.set_status(job_id, "active")
        if job is not None:
            self._activate(job)
        return job

    def list_all_active(self) -> list[ScheduledJob]:
        """Trả toàn bộ job đang `active` để đồng bộ với APScheduler lúc khởi động server."""
        return self.store.list(status="active")

    def request(self, identity: Identity, message: str, *, run_id: str | None = None) -> ScheduleResult:
        """Câu tự nhiên → đề xuất job cần xác nhận (hoặc hỏi lại, hoặc từ chối). Chưa lưu gì."""
        run_id = run_id or f"sch_{uuid4().hex[:12]}"
        tracer = self._tracer(identity, run_id)
        with tracer.timed("node", "parse_request", agent="scheduler", input={"message_chars": len(message)}) as span:
            draft = parse_request(message, identity, self.directory, self.llm)
            span.set_output(
                {
                    "cron": draft.cron,
                    "recipients": draft.recipients,
                    "metrics": draft.metrics,
                    "missing_info": draft.missing_info,
                    "creates_job": draft.creates_job,
                }
            )
        if draft.creates_job:
            return self._reject(identity, run_id, "job_creates_job")
        if draft.missing_info:
            text = " ".join(ASK_TEXT[m] for m in draft.missing_info)
            if draft.rejected_recipients:  # người nhận ngoài công ty bị bỏ thì phải nói rõ, đừng chỉ hỏi lại "cho ai"
                text = (
                    f"Mình đã bỏ {', '.join(draft.rejected_recipients)} vì chỉ gửi được cho nhân viên trong công ty. "
                    + text
                )
            return ScheduleResult(
                outcome="ask_user",
                message=text,
                missing_info=draft.missing_info,
                assumed=draft.assumed,
                rejected_recipients=draft.rejected_recipients,
                run_id=run_id,
            )
        return self._propose(identity, draft, run_id, tracer)

    def schedule_job(
        self,
        identity: Identity,
        cron: str,
        recipients: list[str],
        metrics: list[MetricType],
        channel: Literal["telegram", "web"] = "telegram",
    ) -> dict:
        """Tool `schedule_job` (contracts §6) cho LLM: kiểm và đề xuất, không bao giờ lưu."""
        run_id = f"sch_{uuid4().hex[:12]}"
        draft = JobDraft(cron=cron, recipients=recipients, metrics=metrics, channel=channel)
        result = self._propose(identity, draft, run_id, self._tracer(identity, run_id))
        return result.model_dump(mode="json")

    def _propose(self, identity: Identity, draft: JobDraft, run_id: str, tracer: Tracer) -> ScheduleResult:
        cron = " ".join((draft.cron or "").split())
        metrics = list(dict.fromkeys(draft.metrics))
        recipients = list(dict.fromkeys(draft.recipients))
        with tracer.timed("node", "validate_job", agent="scheduler", input={"cron": cron}) as span:
            reason, status = self._check(identity, cron, recipients, metrics)
            approver = self._approver_for(identity) if status == "pending_approval" and not reason else None
            if status == "pending_approval" and not reason and approver is None:
                reason = "owner_is_top_approver" if identity.role in ("director", "admin") else "no_approver"
            span.set_output({"reason": reason, "status": status})
        if reason:
            return self._reject(identity, run_id, reason, rejected_recipients=draft.rejected_recipients)

        job = ScheduledJob(
            job_id=f"job_{uuid4().hex[:8]}",
            owner=identity,
            cron=cron,
            recipients=recipients,
            metrics=metrics,
            channel=draft.channel,
            status=status,
        )
        with tracer.timed("node", "confirm_with_user", agent="scheduler", input={"job_id": job.job_id}) as span:
            confirmation_id = f"cnf_{uuid4().hex[:12]}"
            now = self.clock()
            self.store.add_confirmation(
                confirmation_id, identity.user_id, {"job": job.model_dump(mode="json"), "run_id": run_id}, now
            )
            span.set_output({"confirmation_id": confirmation_id, "status": status})
        return ScheduleResult(
            outcome="needs_confirmation",
            message=self._readback(job, draft, approver),
            job=job,
            assumed=draft.assumed,
            rejected_recipients=draft.rejected_recipients,
            next_runs=cronlib.next_runs(cron, now, 3),
            confirmation_id=confirmation_id,
            run_id=run_id,
        )

    # ---- luồng A: xác nhận và lưu (gateway/web gọi, không nằm trong allowlist của agent) -----------------------

    def confirm(self, identity: Identity, confirmation_id: str, *, accept: bool = True) -> ScheduleResult:
        """Chính chủ đồng ý hoặc từ chối bản nháp; chỉ ở đây job mới được lưu. Kiểm lại mọi giới hạn lúc lưu."""
        run_id = f"sch_{uuid4().hex[:12]}"
        if identity.channel == "scheduler":
            return self._reject(identity, run_id, "job_creates_job")
        taken = self.store.take_confirmation(confirmation_id, identity.user_id, "accepted" if accept else "declined")
        if taken is None:
            return self._reject(identity, run_id, "confirmation_not_found")
        body, created_at = taken
        run_id = body.get("run_id") or run_id
        if not accept:
            self._audit(run_id, identity, "allow", "declined_by_user")
            return ScheduleResult(
                outcome="rejected", reason="declined_by_user", message=REJECT_TEXT["declined_by_user"]
            )
        if self.clock() - created_at > CONFIRM_TTL:
            return self._reject(identity, run_id, "confirmation_expired")

        tracer = self._tracer(identity, run_id)
        draft_job = ScheduledJob.model_validate(body["job"])
        with tracer.timed("node", "save_job", agent="scheduler", input={"job_id": draft_job.job_id}) as span:
            reason, status = self._check(identity, draft_job.cron, draft_job.recipients, draft_job.metrics)
            approver = self._approver_for(identity) if status == "pending_approval" else None
            if not reason and status == "pending_approval" and approver is None:
                reason = "owner_is_top_approver" if identity.role in ("director", "admin") else "no_approver"
            if reason:
                span.set_output({"reason": reason})
                return self._reject(identity, run_id, reason)
            job = draft_job.model_copy(update={"status": status})
            if not self.store.add_checked(job, self.limits.max_jobs_per_user, self.clock()):
                span.set_output({"reason": "max_jobs_per_user"})
                return self._reject(identity, run_id, "max_jobs_per_user")
            approval_id = self._file_approval(job, run_id, approver) if status == "pending_approval" else None
            if status == "active":
                self._activate(job)
            span.set_output({"job_id": job.job_id, "status": status, "approval_id": approval_id})
        self._audit(run_id, identity, "allow", status)
        outcome = "saved" if status == "active" else "pending_approval"
        message = (
            "Đã lưu lịch."
            if status == "active"
            else f"Đã gửi yêu cầu duyệt tới {self._name(approver or '')}. Lịch sẽ chạy sau khi được duyệt."
        )
        return ScheduleResult(
            outcome=outcome,
            message=message,
            job=job,
            next_runs=cronlib.next_runs(job.cron, self.clock(), 3),
            approval_id=approval_id,
            run_id=run_id,
        )

    def _activate(self, job: ScheduledJob) -> None:
        if self.scheduler is None:
            return
        try:
            self.scheduler.register(job)
        except Exception:  # noqa: BLE001 - job đã lưu; JobScheduler.sync dựng lại lịch khi khởi động
            log.exception("không đăng ký được lịch cho %s", job.job_id)

    def _file_approval(self, job: ScheduledJob, run_id: str, approver: str | None) -> str:
        approval = ApprovalRequest(
            approval_id=f"apr_{uuid4().hex[:12]}",
            run_id=run_id,
            kind="scheduled_job",
            title=f"Duyệt báo cáo định kỳ: {cronlib.describe(job.cron)}",
            payload={
                "job_id": job.job_id,
                "cron": job.cron,
                "recipients": job.recipients,
                "metrics": job.metrics,
                "channel": job.channel,
                "interval_minutes": cronlib.min_interval_minutes(job.cron),
            },
            requested_by=job.owner.user_id,
            approver_user_id=approver or "",
            created_at=self.clock(),
        )
        self.approvals.add(approval)
        return approval.approval_id

    # ---- duyệt lịch dày -------------------------------------------------------------------------------------

    def decide_approval(
        self,
        approver: Identity,
        approval_id: str,
        decision: Literal["approved", "rejected"],
        note: str | None = None,
    ) -> ScheduleResult:
        """Người duyệt quyết định. Chỉ đúng `approver_user_id` của phiếu được quyết (contracts §5)."""
        run_id = f"sch_{uuid4().hex[:12]}"
        approval = self.approvals.get(approval_id)
        if approval is None or approval.kind != "scheduled_job":
            return self._reject(approver, run_id, "approval_not_found")
        run_id = approval.run_id
        if approver.channel == "scheduler" or approver.user_id != approval.approver_user_id:
            self._audit(
                run_id, approver, "deny", "not_approver", tool="schedule_job.approval", resource="scheduler.approvals"
            )
            return ScheduleResult(outcome="rejected", reason="not_approver", message=REJECT_TEXT["not_approver"])
        decided = self.approvals.decide(approval_id, decision, self.clock(), note)
        if decided is None:
            return self._reject(approver, run_id, "already_decided")
        job_id = decided.payload["job_id"]
        self._audit(run_id, approver, "allow", decision, tool="schedule_job.approval", resource="scheduler.approvals")
        if decision == "rejected":
            self.store.delete(job_id)
            return ScheduleResult(
                outcome="rejected",
                reason="rejected_by_approver",
                message="Lịch đã bị từ chối.",
                approval_id=approval_id,
            )
        job = self.store.set_status(job_id, "active")
        if job is None:
            return self._reject(approver, run_id, "job_not_found")
        self._activate(job)
        return ScheduleResult(
            outcome="saved", message="Đã duyệt, lịch bắt đầu chạy.", job=job, approval_id=approval_id, run_id=run_id
        )

    # ---- vòng đời: chủ job và giám đốc được tạm dừng, tiếp tục, xoá; job không có tool tự sửa mình -------------

    def _manageable(self, identity: Identity, job_id: str) -> ScheduledJob | None:
        job = self.store.get(job_id)
        allowed = (
            job is not None
            and identity.channel != "scheduler"
            and (identity.user_id == job.owner.user_id or identity.role == "director")
        )
        if not allowed:
            self._audit(
                f"sch_{uuid4().hex[:12]}", identity, "deny", "not_allowed", tool="schedule_job.manage", action="update"
            )
        return job if allowed else None

    # ---- xem danh sách cho trang quản lý job (chỉ đọc) ------------------------------------------------------------

    def _run_view(self, run: JobRun, job: ScheduledJob) -> dict:
        return {
            "run_id": run.run_id,
            "period": run.period,
            "status": run.status,
            "scheduled_for": run.scheduled_for.isoformat(),
            "started_at": run.started_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "sections_done": run.sections_done,
            "error": run.error,
            "deliveries": [
                {"user_id": u, "name": self._name(u), "status": s}
                for u, s in self.runs.deliveries(job.job_id, run.period).items()
            ],
        }

    def _pending_approvers(self) -> dict[str, str]:
        """job_id → người duyệt của các phiếu `scheduled_job` đang chờ; đọc một lần cho cả danh sách."""
        return {
            a.payload["job_id"]: a.approver_user_id
            for a in self.approvals.list(kind="scheduled_job")
            if a.status == "pending_approval" and a.payload.get("job_id")
        }

    def _job_view(self, job: ScheduledJob, approvers: dict[str, str]) -> dict:
        last = self.runs.list_runs(job.job_id, 1)
        approver = approvers.get(job.job_id) if job.status == "pending_approval" else None
        return {
            "job_id": job.job_id,
            "owner": {"user_id": job.owner.user_id, "name": self._name(job.owner.user_id)},
            "cron": job.cron,
            "schedule_text": cronlib.describe(job.cron),
            "recipients": [{"user_id": r, "name": self._name(r)} for r in job.recipients],
            "metrics": job.metrics,
            "channel": job.channel,
            "status": job.status,
            "approver": {"user_id": approver, "name": self._name(approver)} if approver else None,
            "next_runs": [t.isoformat() for t in cronlib.next_runs(job.cron, self.clock(), 3)]
            if job.status == "active"
            else [],
            "last_run": self._run_view(last[0], job) if last else None,
        }

    def list_jobs(self, identity: Identity) -> list[dict]:
        """Job mà người này được quản lý: của chính họ, hoặc tất cả nếu là giám đốc. Job không xem được job khác."""
        if identity.channel == "scheduler":
            return []
        jobs = self.store.list() if identity.role == "director" else self.store.list(owner_id=identity.user_id)
        # Chỉ đọc phiếu duyệt khi có job chờ duyệt, và đúng một lần (tránh N+1 theo từng job).
        approvers = self._pending_approvers() if any(j.status == "pending_approval" for j in jobs) else {}
        return [self._job_view(j, approvers) for j in jobs]

    def list_runs(self, identity: Identity, job_id: str, limit: int = 20) -> list[dict] | None:
        """Lịch sử chạy của một job, hoặc None nếu không được xem (cùng quyền với tạm dừng, xoá)."""
        job = self.store.get(job_id)
        if job is None or identity.channel == "scheduler":
            return None
        if identity.user_id != job.owner.user_id and identity.role != "director":
            return None
        return [self._run_view(r, job) for r in self.runs.list_runs(job_id, limit)]

    def pause(self, identity: Identity, job_id: str) -> ScheduleResult:
        job = self._manageable(identity, job_id)
        if job is None:
            return ScheduleResult(outcome="rejected", reason="not_allowed", message=REJECT_TEXT["not_allowed"])
        if job.status == "pending_approval":
            # Nếu cho dừng rồi tiếp tục thì job dày sẽ thành active mà chưa ai duyệt.
            return ScheduleResult(
                outcome="rejected", reason="awaiting_approval", message=REJECT_TEXT["awaiting_approval"]
            )
        updated = self.store.set_status(job_id, "paused")
        if self.scheduler:
            self.scheduler.unregister(job_id)
        self._audit(f"sch_{uuid4().hex[:12]}", identity, "allow", "paused", tool="schedule_job.manage", action="update")
        return ScheduleResult(outcome="saved", message="Đã tạm dừng job.", job=updated)

    def resume(self, identity: Identity, job_id: str) -> ScheduleResult:
        job = self._manageable(identity, job_id)
        if job is None or job.status != "paused":
            return ScheduleResult(outcome="rejected", reason="not_allowed", message=REJECT_TEXT["not_allowed"])
        run_id = f"sch_{uuid4().hex[:12]}"
        # Kiểm lại như lúc lưu (người nhận còn làm việc, khoảng cách tối thiểu). Job đã qua duyệt nên bỏ qua kết
        # luận "cần duyệt" của _check, chỉ xét lý do từ chối.
        reason, _ = self._check(job.owner, job.cron, job.recipients, job.metrics, existing=True)
        if reason:
            return self._reject(identity, run_id, reason)
        updated = self.store.set_status(job_id, "active")
        self._activate(updated)
        self._audit(
            f"sch_{uuid4().hex[:12]}", identity, "allow", "resumed", tool="schedule_job.manage", action="update"
        )
        return ScheduleResult(outcome="saved", message="Đã tiếp tục job.", job=updated)

    def delete(self, identity: Identity, job_id: str) -> ScheduleResult:
        job = self._manageable(identity, job_id)
        if job is None:
            return ScheduleResult(outcome="rejected", reason="not_allowed", message=REJECT_TEXT["not_allowed"])
        self.store.delete(job_id)
        if self.scheduler:
            self.scheduler.unregister(job_id)
        self._audit(
            f"sch_{uuid4().hex[:12]}", identity, "allow", "deleted", tool="schedule_job.manage", action="delete"
        )
        return ScheduleResult(outcome="saved", message="Đã xoá job.")


def register_tools(registry: ToolRegistry, service: ScheduleService) -> None:
    """Đăng ký `schedule_job` vào ToolRegistry. `confirm` và `decide_approval` cố ý không đăng ký."""

    def schedule_job(
        identity: Identity,
        cron: str,
        recipients: list[str],
        metrics: list[MetricType],
        channel: Literal["telegram", "web"] = "telegram",
    ) -> dict:
        return service.schedule_job(identity, cron, recipients, metrics, channel)

    # Module dùng `from __future__ import annotations`, còn registry dựng schema từ chữ ký nên cần kiểu thật.
    schedule_job.__annotations__ = {
        "identity": Identity,
        "cron": str,
        "recipients": list[str],
        "metrics": list[MetricType],
        "channel": Literal["telegram", "web"],
        "return": dict,
    }
    schedule_job.__doc__ = DESCRIPTION
    registry.register(schedule_job, name="schedule_job", description=DESCRIPTION, side_effect=True)
