"""Luồng B của UC-06: workflow báo cáo mỗi kỳ có checkpoint, resume và gửi đúng một lần (spec UC-06 §3, §6 K5).

    trigger → claim (job_id:period) → collect ×5 → compose → validate → [template_only] → send → mark_sent

- **Scheduler chỉ gọi `trigger`.** `trigger` quyết định có chạy không (job còn hiệu lực, người còn làm việc,
  kỳ chưa bị bỏ lỡ, chưa có run cho `job_id:period`), phần còn lại là một đồ thị LangGraph.
- **Checkpoint từng nhóm.** Đồ thị dùng SQLite (`var/checkpoints.db`), `thread_id = run_id`. Tiến trình chết sau 2/5
  nhóm thì lần chạy sau lấy lại đúng `run_id` từ `job_runs` rồi chạy tiếp ở nhóm thứ 3; nhóm xong không gọi lại nguồn.
- **Gửi đúng một lần**, hai lớp (xem `runs.py`): khoá `job_id:period` chặn kích hoạt lặp, và khoá theo người nhận ghi
  `sending` trước khi gửi. Resume gặp `sending` thì dừng `failed` kèm cảnh báo, không gửi lại mù quáng.
- **Nguồn lỗi vẫn gửi.** Nhóm lỗi hoặc ngoài quyền là `missing`/`denied`, báo cáo vẫn đi với dòng cảnh báo ở đầu.
- **Nhận xét LLM được kiểm.** Số không có trong dữ liệu thì cho sửa tối đa 2 lần, rồi gửi bảng số thuần.
- Chạy với `Identity` của chủ job (`channel="scheduler"`); ngoài quyền thì nhóm đó `denied`, không dùng quyền cao hơn.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from opsagent.core.schemas import ErrorInfo, Identity, MetricType, ScheduledJob, merge_dict
from opsagent.core.trace import Tracer
from opsagent.policy import audit
from opsagent.scheduler import cron as cronlib
from opsagent.scheduler.channel import ChatSender, SendError
from opsagent.scheduler.directory import Directory
from opsagent.scheduler.metrics import SOURCES, SourceError, SqliteSources
from opsagent.scheduler.narrator import Narrator
from opsagent.scheduler.render import render_report
from opsagent.scheduler.runner import MISFIRE_GRACE_SECONDS, JobScheduler
from opsagent.scheduler.runs import RunStore
from opsagent.scheduler.schemas import ALL_METRICS, MetricSection, WeeklyReport
from opsagent.scheduler.store import JobStore
from opsagent.scheduler.validator import SourceValidator, check_narrative

log = logging.getLogger("opsagent.graph.report")

Collector = Callable[[MetricType, Identity, datetime, str], MetricSection]
Validator = Callable[[WeeklyReport], list[str]]
SourceCheck = Callable[[WeeklyReport], dict[str, str]]  # nhóm -> lý do lệch nguồn

LEASE = timedelta(minutes=5)
SECTION_TIMEOUT = 10.0  # giây mỗi nhóm số liệu (contracts §6)
SOURCE_RETRIES = 2
SEND_RETRIES = 2
LLM_RETRIES = 2  # số lần sửa nhận xét tối đa (contracts §4)

RunStatus = Literal[
    "sent", "failed", "skipped_duplicate", "skipped_failed", "locked", "paused", "skipped_misfire", "no_job"
]


@dataclass(frozen=True)
class RunOutcome:
    status: RunStatus
    run_id: str | None = None
    detail: str | None = None


class ReportState(TypedDict):
    run_id: str
    job: dict
    period: str
    scheduled_for: str
    unit: str
    sections: Annotated[dict[str, dict], merge_dict]  # metric -> MetricSection (đã xong thì nằm trong checkpoint)
    report: dict | None
    feedback: list[str]  # số trong nhận xét không có trong dữ liệu, đưa lại cho LLM sửa
    llm_retries: int
    send_error: str | None


class ReportWorkflow:
    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        sender: ChatSender,
        collect: Collector | None = None,
        db_dir: Path | str | None = None,
        directory: Directory | None = None,
        narrator: Narrator | None = None,
        validator: Validator = check_narrative,
        source_validator: SourceCheck | None = None,
        scheduler: JobScheduler | None = None,
        clock: Callable[[], datetime] | None = None,
        audit_path: Path | str | None = None,
        trace_root: Path | str | None = None,
        lease: timedelta = LEASE,
        misfire_grace: timedelta = timedelta(seconds=MISFIRE_GRACE_SECONDS),
        section_timeout: float = SECTION_TIMEOUT,
    ):
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self.jobs = JobStore(data_dir / "scheduler.db")
        self.runs = RunStore(data_dir / "scheduler.db")
        self.sender = sender
        sources = None if collect else SqliteSources(db_dir)
        self.collect = collect or sources.collect
        self.directory = directory or Directory.load()
        self.narrator = narrator
        self.validator = validator
        # Lớp (b) bật mặc định khi dùng nguồn thật; truyền `collect` riêng (test) thì phải tự đưa vào nếu muốn.
        self.source_validator = source_validator or (SourceValidator(sources.db_dir) if sources else None)
        self.scheduler = scheduler
        self.clock = clock or (lambda: datetime.now(cronlib.TZ))
        self.audit_path = Path(audit_path) if audit_path else None
        self.trace_root = Path(trace_root) if trace_root else None
        self.lease, self.misfire_grace, self.section_timeout = lease, misfire_grace, section_timeout
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="metric")
        self._conn = sqlite3.connect(data_dir / "checkpoints.db", check_same_thread=False)
        self.graph = self._build(SqliteSaver(self._conn))

    def close(self) -> None:
        self._pool.shutdown(wait=False)
        self._conn.close()

    # ---- hạ tầng nhỏ ----------------------------------------------------------------------------------------

    def _audit(self, run_id: str, user_id: str, decision: str, reason: str, *, tool: str, resource: str, action: str):
        audit.append(
            run_id=run_id,
            user_id=user_id,
            agent="scheduler",
            tool=tool,
            resource=resource,
            action=action,
            decision=decision,
            reason=reason,
            path=self.audit_path,
        )

    def _tracer(self, job: ScheduledJob, period: str, run_id: str) -> Tracer:
        o = job.owner
        return Tracer(
            run_id,
            root=self.trace_root,
            user_id=o.user_id,
            role=o.role,
            department=o.department,
            job_id=job.job_id,
            period=period,
        )

    # ---- đồ thị ----------------------------------------------------------------------------------------------

    def _build(self, saver: SqliteSaver):
        g = StateGraph(ReportState)
        previous: str = START
        for metric in ALL_METRICS:
            name = f"collect_{metric}"
            g.add_node(name, self._node(name, partial(self._collect_metric, metric)))
            g.add_edge(previous, name)
            previous = name
        g.add_node("compose", self._node("compose", self._compose))
        g.add_node("validate", self._node("validate_numbers", self._validate))
        g.add_node("template_only", self._node("template_only", self._template_only))
        g.add_node("send", self._node("send_report", self._send))
        g.add_edge(previous, "compose")
        g.add_edge("compose", "validate")
        g.add_conditional_edges(
            "validate",
            self._route_after_validate,
            {"compose": "compose", "template_only": "template_only", "send": "send"},
        )
        g.add_edge("template_only", "send")
        g.add_edge("send", END)
        return g.compile(checkpointer=saver)

    def _node(self, name: str, fn: Callable[[ReportState, Any], dict]):
        """Bọc mỗi node: gia hạn khoá thuê (còn sống thì không bị tiến trình khác tiếp quản) và ghi một span trace."""

        def run(state: ReportState) -> dict:
            self.runs.renew(state["run_id"], self.clock(), self.lease)
            job = ScheduledJob.model_validate(state["job"])
            with self._tracer(job, state["period"], state["run_id"]).timed("node", name, agent="scheduler") as span:
                return fn(state, span)

        return run

    def _gather(self, metric: MetricType, owner: Identity, scheduled_for: datetime, unit: str) -> MetricSection:
        """Một nhóm số liệu với timeout và retry; lỗi nguồn thành `missing` chứ không làm hỏng cả báo cáo."""
        as_of = scheduled_for.astimezone(cronlib.TZ).date().isoformat()
        error: ErrorInfo | None = None
        for _ in range(SOURCE_RETRIES + 1):
            future = self._pool.submit(self.collect, metric, owner, scheduled_for, unit)
            try:
                return future.result(timeout=self.section_timeout)
            except FutureTimeout:
                error = ErrorInfo(
                    code="tool_timeout",
                    message=f"nguồn {SOURCES[metric][0]} không phản hồi trong {self.section_timeout:g} giây",
                    retryable=True,
                )
            except SourceError as exc:
                error = exc.info()
                if not exc.retryable:
                    break
            except Exception as exc:  # noqa: BLE001 - lỗi lạ của một nguồn không được làm mất cả báo cáo
                error = ErrorInfo(code="internal", message=f"nguồn lỗi ({type(exc).__name__})", retryable=False)
                break
        return MetricSection(metric=metric, status="missing", error=error, as_of=as_of)

    def _collect_metric(self, metric: MetricType, state: ReportState, span) -> dict:
        job = ScheduledJob.model_validate(state["job"])
        if metric not in job.metrics or metric in state["sections"]:
            return {}  # job không yêu cầu nhóm này, hoặc đã có từ checkpoint: không gọi lại nguồn
        owner = job.owner.model_copy(update={"channel": "scheduler"})
        section = self._gather(metric, owner, datetime.fromisoformat(state["scheduled_for"]), state["unit"])
        self.runs.add_section(state["run_id"], metric)
        span.set_output({"metric": metric, "status": section.status})
        return {"sections": {metric: section.model_dump(mode="json")}}

    def _report(self, state: ReportState) -> WeeklyReport:
        job = ScheduledJob.model_validate(state["job"])
        sections = [MetricSection.model_validate(state["sections"][m]) for m in ALL_METRICS if m in job.metrics]
        return WeeklyReport(
            job_id=job.job_id,
            period=state["period"],
            sections=sections,
            incomplete=[s.metric for s in sections if s.status != "ok"],
        )

    def _compose(self, state: ReportState, span) -> dict:
        report = self._report(state)
        if self.narrator:
            try:
                report.narrative = self.narrator(report, state["feedback"]) or None
            except Exception:  # noqa: BLE001 - LLM lỗi thì vẫn gửi bảng số, không mất báo cáo
                log.exception("narrator lỗi; gửi báo cáo không có nhận xét")
        span.set_output({"incomplete": report.incomplete, "has_narrative": report.narrative is not None})
        return {"report": report.model_dump(mode="json")}

    def _validate(self, state: ReportState, span) -> dict:
        report = WeeklyReport.model_validate(state["report"])
        mismatched = self._drop_unverified(report, state)
        errors = [] if mismatched else self.validator(report)
        span.set_output({"errors": errors, "source_mismatch": mismatched})
        if mismatched:
            report.validated = True  # phần còn lại đã đối chiếu khớp nguồn
            return {"report": report.model_dump(mode="json"), "feedback": []}
        if errors and report.narrative:
            return {"feedback": errors, "llm_retries": state["llm_retries"] + 1}
        report.validated = not errors
        return {"report": report.model_dump(mode="json"), "feedback": []}

    def _drop_unverified(self, report: WeeklyReport, state: ReportState) -> dict[str, str]:
        """Lớp (b): nhóm lệch nguồn thành `missing` (bỏ số, nêu trong cảnh báo), bỏ nhận xét vì có thể trích số đó."""
        if self.source_validator is None:
            return {}
        mismatched = self.source_validator(report)
        if not mismatched:
            return {}
        owner = ScheduledJob.model_validate(state["job"]).owner
        for i, section in enumerate(report.sections):
            if section.metric in mismatched:
                report.sections[i] = MetricSection(
                    metric=section.metric,
                    status="missing",
                    error=ErrorInfo(code="validation_failed", message="số liệu không khớp nguồn khi đối chiếu"),
                    as_of=section.as_of,
                )
                reason = f"source_mismatch {section.metric}: {mismatched[section.metric]}"
                self._audit(
                    state["run_id"], owner.user_id, "deny", reason,
                    tool="validate_numbers", resource="scheduler.runs", action="run",
                )  # fmt: skip
        report.incomplete = [s.metric for s in report.sections if s.status != "ok"]
        report.narrative = None
        return mismatched

    def _route_after_validate(self, state: ReportState) -> str:
        if not state["feedback"]:
            return "send"
        return "compose" if state["llm_retries"] <= LLM_RETRIES else "template_only"

    def _template_only(self, state: ReportState, span) -> dict:
        """Nhận xét vẫn sai sau 2 lần sửa: bỏ nhận xét, gửi bảng số thuần (bảng do code điền)."""
        report = WeeklyReport.model_validate(state["report"])
        report.narrative, report.validated = None, True
        span.set_output({"dropped_narrative": True, "bad_numbers": state["feedback"]})
        return {"report": report.model_dump(mode="json"), "feedback": []}

    def _send_with_retry(self, owner: Identity, user_id: str, text: str) -> None:
        for attempt in range(SEND_RETRIES + 1):
            try:
                self.sender(owner, user_id, text)
                return
            except SendError as exc:
                if not exc.retryable or attempt == SEND_RETRIES:
                    raise

    def _send(self, state: ReportState, span) -> dict:
        job = ScheduledJob.model_validate(state["job"])
        report = WeeklyReport.model_validate(state["report"])
        text = render_report(report)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        owner = job.owner.model_copy(update={"channel": "scheduler"})
        failures: list[str] = []
        audit_args = {"tool": "send_chat_message", "resource": "chat.message", "action": "send"}
        for user in job.recipients:
            start = self.runs.begin_delivery(job.job_id, state["period"], user)
            if start == "sent":
                continue
            if start == "unknown":
                # đã ghi `sending` nhưng không biết tin đã đi chưa: không gửi lại, báo để người vận hành xử lý
                failures.append(f"{user}: không xác định được tin đã gửi chưa")
                self._audit(state["run_id"], owner.user_id, "deny", f"delivery_unknown to={user}", **audit_args)
                continue
            try:
                self._send_with_retry(owner, user, text)
            except SendError as exc:
                self.runs.set_delivery(job.job_id, state["period"], user, "pending")
                failures.append(f"{user}: {exc}")
                self._audit(state["run_id"], owner.user_id, "deny", f"send_failed to={user}", **audit_args)
                continue
            self.runs.set_delivery(job.job_id, state["period"], user, "sent")
            # nội dung báo cáo không vào audit, chỉ ghi người nhận và băm
            self._audit(state["run_id"], owner.user_id, "allow", f"to={user} sha256={digest}", **audit_args)
        span.set_output({"recipients": job.recipients, "failures": len(failures)})
        return {"send_error": "; ".join(failures) or None}

    # ---- điểm vào cho scheduler ------------------------------------------------------------------------------

    def trigger(self, job_id: str, period: str, scheduled_for: datetime, *, retry_failed: bool = False) -> RunOutcome:
        """Việc duy nhất scheduler làm đến kỳ. `retry_failed=True` để người vận hành chạy lại kỳ đã `failed`."""
        now = self.clock()
        job = self.jobs.get(job_id)
        run_ref = f"trg_{job_id}"
        if job is None:
            return RunOutcome("no_job")
        if job.status != "active":
            return RunOutcome("no_job", detail=f"job {job.status}")

        gone = [u for u in (job.owner.user_id, *job.recipients) if not self.directory.is_active(u)]
        if gone:
            # chủ job hoặc người nhận không còn làm việc: tạm dừng job, không gửi cho người đã nghỉ
            self.jobs.set_status(job_id, "paused")
            if self.scheduler:
                self.scheduler.unregister(job_id)
            self._audit(
                run_ref, job.owner.user_id, "deny", f"paused_inactive_user {','.join(gone)}",
                tool="schedule_job.run", resource="scheduler.jobs", action="run",
            )  # fmt: skip
            return RunOutcome("paused", detail=", ".join(gone))

        if self.runs.get(job_id, period) is None and now - scheduled_for > self.misfire_grace:
            return self.on_missed(job_id, period, scheduled_for)

        claim = self.runs.claim(job_id, period, scheduled_for, now, self.lease, retry_failed=retry_failed)
        meta = {"tool": "schedule_job.run", "resource": "scheduler.runs", "action": "run"}
        if claim.outcome == "duplicate":
            self._audit(claim.run_id or run_ref, job.owner.user_id, "allow", "skip_duplicate", **meta)
            return RunOutcome("skipped_duplicate", claim.run_id, claim.status)
        if claim.outcome == "locked":
            return RunOutcome("locked", claim.run_id)
        if claim.outcome == "failed_before":
            return RunOutcome("skipped_failed", claim.run_id)

        config = {"configurable": {"thread_id": claim.run_id}}
        initial: ReportState = {
            "run_id": claim.run_id,
            "job": job.model_dump(mode="json"),
            "period": period,
            "scheduled_for": scheduled_for.isoformat(),
            "unit": cronlib.period_unit(job.cron),
            "sections": {},
            "report": None,
            "feedback": [],
            "llm_retries": 0,
            "send_error": None,
        }
        try:
            snapshot = self.graph.get_state(config)
            if snapshot.next:
                self.graph.invoke(None, config)  # resume: chạy tiếp từ node dở dang, node đã xong không chạy lại
            elif not snapshot.values:
                self.graph.invoke(initial, config)
            elif claim.outcome == "resume":
                # Đồ thị đã chạy xong (kỳ `failed` được chạy lại, hoặc chết ngay trước khi chốt trạng thái): chỉ gửi nốt
                # người chưa nhận, không lấy lại số liệu. Người đã `sent` bị bỏ qua, người `sending` vẫn dừng.
                self._node("send_report", self._send)(snapshot.values)
            send_error = self._send_error(config)
        except BaseException:
            self.runs.release(claim.run_id, self.clock())  # thoát có kiểm soát giữa chừng thì cho resume ngay
            raise
        return self._finalize(job, period, claim.run_id, send_error)

    def _send_error(self, config: dict) -> str | None:
        return (self.graph.get_state(config).values or {}).get("send_error")

    def _finalize(self, job: ScheduledJob, period: str, run_id: str, send_error: str | None) -> RunOutcome:
        delivered = self.runs.deliveries(job.job_id, period)
        missing = [u for u in job.recipients if delivered.get(u) != "sent"]
        if not missing:
            self.runs.finish(run_id, "sent", self.clock())
            return RunOutcome("sent", run_id)
        error = "; ".join(filter(None, ["chưa gửi được cho: " + ", ".join(missing), send_error]))
        self.runs.finish(run_id, "failed", self.clock(), error)
        self._audit(
            run_id, job.owner.user_id, "deny", "run_failed " + error,
            tool="schedule_job.run", resource="scheduler.runs", action="run",
        )  # fmt: skip
        return RunOutcome("failed", run_id, error)

    def on_missed(self, job_id: str, period: str, scheduled_for: datetime) -> RunOutcome:
        """Lịch bị bỏ lỡ quá hạn chạy bù: ghi `skipped_misfire`, audit và báo chủ job; không chạy dồn nhiều kỳ."""
        job = self.jobs.get(job_id)
        claim = self.runs.record_skip(job_id, period, scheduled_for, self.clock(), "misfire")
        if job is None or claim.outcome == "duplicate":
            return RunOutcome("skipped_duplicate" if claim.outcome == "duplicate" else "no_job", claim.run_id)
        self._audit(
            claim.run_id or f"trg_{job_id}", job.owner.user_id, "deny", f"skipped_misfire {period}",
            tool="schedule_job.run", resource="scheduler.runs", action="run",
        )  # fmt: skip
        try:
            owner = job.owner.model_copy(update={"channel": "scheduler"})
            self.sender(
                owner, job.owner.user_id, f"Báo cáo kỳ {period} đã bị bỏ lỡ do hệ thống tạm dừng, không gửi bù."
            )
        except SendError:
            log.warning("không báo được cho chủ job %s về kỳ bị bỏ lỡ", job_id)
        return RunOutcome("skipped_misfire", claim.run_id)
