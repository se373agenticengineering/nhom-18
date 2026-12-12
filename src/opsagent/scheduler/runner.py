"""Scheduler UC-06: APScheduler với jobstore SQLite, **chỉ kích hoạt workflow** (spec UC-06 §3 node `trigger`).

Hàm kích hoạt không chứa logic nghiệp vụ: nó tính `period` từ thời điểm lịch rồi gọi `handler(job_id, period,
scheduled_for)`; dedupe `job_id:period`, lấy số liệu và gửi báo cáo là việc của workflow báo cáo (issue riêng).

Cron được lưu và chấm theo chuẩn, còn APScheduler 3.x đánh số thứ trong tuần lệch một ngày, nên mọi job đi qua
`cron.to_trigger` (đổi sang tên thứ) trước khi vào jobstore. Chỉ job `active` được đăng ký; `pending_approval`
và `paused` không có lịch chạy.

Mỗi tiến trình có một handler (biến module), vì jobstore chỉ lưu được tham chiếu tới hàm cấp module `fire`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler

from opsagent.core.schemas import ScheduledJob
from opsagent.policy import audit
from opsagent.scheduler import cron as cronlib

log = logging.getLogger("opsagent.scheduler")

TriggerHandler = Callable[[str, str, datetime], None]  # (job_id, period, scheduled_for)
MissedHandler = Callable[[str, str, datetime], None]  # cùng chữ ký: lịch bị bỏ lỡ quá hạn chạy bù

# Lịch bị bỏ lỡ (scheduler tắt đúng giờ chạy) được chạy bù trong ngần này giây; quá hạn thì bỏ, không dồn nhiều kỳ.
MISFIRE_GRACE_SECONDS = 6 * 3600

_handler: TriggerHandler | None = None


def dispatch(job_id: str, cron: str, scheduled_for: datetime) -> None:
    """Tính `period` từ thời điểm lịch rồi giao cho workflow; không làm gì khác."""
    if _handler is None:
        raise RuntimeError("scheduler chưa có handler; gọi JobScheduler.start() trước")
    with audit.via_context("schedule"):  # lượt chạy theo lịch: audit ghi `schedule`, không phải người hay trợ lý
        _handler(job_id, cronlib.period_for(cron, scheduled_for), scheduled_for)


def fire(job_id: str, cron: str) -> None:
    """Hàm APScheduler gọi đến kỳ. Chạy bù thì `scheduled_for` vẫn là thời điểm lịch, không phải lúc chạy."""
    now = datetime.now(cronlib.TZ)
    dispatch(job_id, cron, cronlib.previous_fire(cron, now) or now)


class JobScheduler:
    def __init__(
        self,
        db_path: Path | str,
        handler: TriggerHandler,
        on_missed: MissedHandler | None = None,
        *,
        db_url: str | None = None,
    ):
        self._handler = handler
        self._on_missed = on_missed
        resolved_url = (db_url or "").strip()
        if not resolved_url and os.getenv("OPSAGENT_USE_CLOUD_DB") == "1":
            resolved_url = os.getenv("NEON_DATABASE_URL", "").strip()
        if resolved_url.startswith("postgresql://") and "+psycopg" not in resolved_url:
            resolved_url = "postgresql+psycopg://" + resolved_url[len("postgresql://") :]
        url = resolved_url or f"sqlite:///{Path(db_path).resolve().as_posix()}"
        self.scheduler = BackgroundScheduler(
            jobstores={"default": SQLAlchemyJobStore(url=url, tablename="apscheduler_jobs")},
            timezone=cronlib.TZ,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": MISFIRE_GRACE_SECONDS},
        )
        if on_missed:
            self.scheduler.add_listener(self._missed, EVENT_JOB_MISSED)

    def _missed(self, event: JobExecutionEvent) -> None:
        """APScheduler bỏ lỡ lịch quá `misfire_grace_time`: báo cho workflow ghi `skipped_misfire`."""
        job = self.scheduler.get_job(event.job_id)
        if job is not None and self._on_missed is not None:
            cron = job.args[1]
            self._on_missed(event.job_id, cronlib.period_for(cron, event.scheduled_run_time), event.scheduled_run_time)

    def start(self, *, paused: bool = False) -> None:
        global _handler
        _handler = self._handler
        self.scheduler.start(paused=paused)

    def shutdown(self, wait: bool = False) -> None:
        global _handler
        self.scheduler.shutdown(wait=wait)
        _handler = None

    def register(self, job: ScheduledJob) -> bool:
        """Đăng ký lịch của job `active`; job khác trạng thái thì gỡ lịch (nếu có) và trả False."""
        if job.status != "active":
            self.unregister(job.job_id)
            return False
        self.scheduler.add_job(
            fire,
            trigger=cronlib.to_trigger(job.cron),
            args=[job.job_id, job.cron],
            id=job.job_id,
            replace_existing=True,
        )
        return True

    def unregister(self, job_id: str) -> None:
        try:
            self.scheduler.remove_job(job_id)
        except JobLookupError:
            pass

    def sync(self, jobs: Iterable[ScheduledJob]) -> None:
        """Đưa jobstore khớp danh sách job: đăng ký job `active`, gỡ lịch không còn job tương ứng."""
        active = {j.job_id: j for j in jobs if j.status == "active"}
        for stale in {j.id for j in self.scheduler.get_jobs()} - active.keys():
            self.unregister(stale)
        for job in active.values():
            self.register(job)

    def next_run_time(self, job_id: str) -> datetime | None:
        job = self.scheduler.get_job(job_id)
        return getattr(job, "next_run_time", None) if job else None
