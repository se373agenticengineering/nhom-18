"""JobScheduler: APScheduler jobstore SQLite, chỉ kích hoạt workflow (UC-06, issue #52)."""

from datetime import datetime

import pytest

from opsagent.core.schemas import Identity, ScheduledJob
from opsagent.scheduler import cron, runner
from opsagent.scheduler.runner import JobScheduler

OWNER = Identity(
    user_id="emp_011", department="ops", role="manager", branch="q1", channel="web", channel_user_id="cu-emp_011"
)


def make_job(job_id="job_1", expr="0 8 * * 1", status="active"):
    return ScheduledJob(
        job_id=job_id,
        owner=OWNER,
        cron=expr,
        recipients=["emp_011"],
        metrics=["top_items"],
        channel="telegram",
        status=status,
    )


@pytest.fixture
def scheduler(tmp_path):
    calls = []
    s = JobScheduler(tmp_path / "scheduler.db", handler=lambda *args: calls.append(args))
    s.calls = calls
    s.start(paused=True)  # có jobstore thật nhưng không chạy job
    yield s
    s.shutdown()


def test_standard_monday_cron_runs_on_monday(scheduler):
    assert scheduler.register(make_job())
    assert scheduler.next_run_time("job_1").weekday() == 0


def test_only_active_jobs_are_scheduled(scheduler):
    assert not scheduler.register(make_job("p", status="pending_approval"))
    assert not scheduler.register(make_job("q", status="paused"))
    assert scheduler.scheduler.get_jobs() == []


def test_pausing_removes_the_schedule(scheduler):
    scheduler.register(make_job())
    scheduler.register(make_job(status="paused"))
    assert scheduler.next_run_time("job_1") is None


def test_schedule_survives_a_restart(tmp_path):
    first = JobScheduler(tmp_path / "scheduler.db", handler=lambda *a: None)
    first.start(paused=True)
    first.register(make_job())
    first.shutdown()

    second = JobScheduler(tmp_path / "scheduler.db", handler=lambda *a: None)
    second.start(paused=True)
    try:
        assert second.next_run_time("job_1").weekday() == 0
    finally:
        second.shutdown()


def test_sync_registers_active_and_drops_stale(scheduler):
    scheduler.register(make_job("stale"))
    scheduler.sync([make_job("keep"), make_job("wait", status="pending_approval")])
    assert {j.id for j in scheduler.scheduler.get_jobs()} == {"keep"}


def test_trigger_only_hands_period_to_the_workflow(scheduler):
    scheduled = datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)
    runner.dispatch("job_1", "0 8 * * 1", scheduled)
    assert scheduler.calls == [("job_1", "2026-W45", scheduled)]


def test_scheduled_run_is_audited_as_schedule(monkeypatch):
    """Handler của lượt chạy theo lịch chạy trong context via=schedule, và context được trả lại sau đó."""
    from opsagent.policy import audit

    seen: list[str | None] = []
    monkeypatch.setattr(runner, "_handler", lambda job_id, period, at: seen.append(audit.current_via()))
    runner.dispatch("job_1", "0 8 * * 1", datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ))
    assert seen == ["schedule"] and audit.current_via() is None


def test_late_run_keeps_the_scheduled_period(scheduler, monkeypatch):
    """Chạy bù lúc Thứ Tư vẫn mang kỳ của lịch Thứ Hai, để dedupe `job_id:period` không đổi khoá."""

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 4, 9, 0, tzinfo=tz or cron.TZ)

    monkeypatch.setattr(runner, "datetime", FakeDatetime)
    runner.fire("job_1", "0 8 * * 1")
    job_id, period, scheduled_for = scheduler.calls[0]
    assert (job_id, period) == ("job_1", "2026-W45")
    assert scheduled_for == datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)


def test_dispatch_needs_a_handler():
    with pytest.raises(RuntimeError):
        runner.dispatch("job_1", "0 8 * * 1", datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ))
