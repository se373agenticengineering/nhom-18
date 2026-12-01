"""RunStore: idempotency, khoá thuê và chống gửi trùng (UC-06, issue #53)."""

import threading
from datetime import datetime, timedelta

import pytest

from opsagent.scheduler.runs import RunStore

from .conftest import PERIOD, SCHEDULED

NOW = datetime(2026, 11, 2, 8, 0, 5, tzinfo=SCHEDULED.tzinfo)
LEASE = timedelta(minutes=5)


@pytest.fixture
def runs(tmp_path):
    return RunStore(tmp_path / "scheduler.db")


def claim(runs, now=NOW, **kw):
    return runs.claim("job_1", PERIOD, SCHEDULED, now, LEASE, **kw)


def test_first_claim_is_new_and_creates_a_running_row(runs):
    c = claim(runs)
    row = runs.get("job_1", PERIOD)
    assert (c.outcome, row.status, row.run_id) == ("new", "running", c.run_id)
    assert row.idempotency_key == f"job_1:{PERIOD}" and row.scheduled_for == SCHEDULED


def test_second_claim_while_the_lease_is_valid_is_locked(runs):
    first = claim(runs)
    second = claim(runs, NOW + timedelta(minutes=1))
    assert (second.outcome, second.run_id) == ("locked", first.run_id)


def test_expired_lease_is_taken_over_with_the_same_run_id(runs):
    """Tiến trình trước chết nên khoá hết hạn: tiến trình sau tiếp quản đúng run cũ để resume, không sinh run mới."""
    first = claim(runs)
    taken = claim(runs, NOW + LEASE + timedelta(seconds=1))
    assert (taken.outcome, taken.run_id) == ("resume", first.run_id)


def test_released_lease_allows_an_immediate_resume(runs):
    first = claim(runs)
    runs.release(first.run_id, NOW)
    assert claim(runs, NOW).outcome == "resume"


def test_renew_extends_the_lease(runs):
    first = claim(runs)
    runs.renew(first.run_id, NOW + timedelta(minutes=4), LEASE)
    assert claim(runs, NOW + timedelta(minutes=6)).outcome == "locked"


def test_sent_and_skipped_runs_are_never_run_again(runs):
    c = claim(runs)
    runs.finish(c.run_id, "sent", NOW)
    again = claim(runs, NOW + timedelta(days=1))
    assert (again.outcome, again.status) == ("duplicate", "sent")
    runs.record_skip("job_2", PERIOD, SCHEDULED, NOW, "misfire")
    assert runs.claim("job_2", PERIOD, SCHEDULED, NOW, LEASE).outcome == "duplicate"


def test_failed_run_is_not_retried_automatically_but_can_be_on_request(runs):
    c = claim(runs)
    runs.finish(c.run_id, "failed", NOW, "kênh hỏng")
    assert claim(runs).outcome == "failed_before"
    retry = claim(runs, retry_failed=True)
    assert (retry.outcome, retry.run_id) == ("resume", c.run_id)
    assert runs.get("job_1", PERIOD).status == "running"


def test_sections_done_is_recorded_once_each(runs):
    c = claim(runs)
    for metric in ("revenue_by_branch", "top_items", "revenue_by_branch"):
        runs.add_section(c.run_id, metric)
    assert runs.get_by_run_id(c.run_id).sections_done == ["revenue_by_branch", "top_items"]


def test_only_one_of_many_concurrent_claims_runs(runs):
    outcomes = []

    def go():
        outcomes.append(claim(runs).outcome)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("new") == 1 and outcomes.count("locked") == 7


# ---- gửi từng người ----


def test_delivery_is_marked_sending_before_the_send(runs):
    assert runs.begin_delivery("job_1", PERIOD, "emp_001") == "go"
    assert runs.deliveries("job_1", PERIOD) == {"emp_001": "sending"}


def test_a_sending_row_on_resume_means_unknown_not_resend(runs):
    runs.begin_delivery("job_1", PERIOD, "emp_001")
    assert runs.begin_delivery("job_1", PERIOD, "emp_001") == "unknown"


def test_a_sent_delivery_is_never_sent_again(runs):
    runs.begin_delivery("job_1", PERIOD, "emp_001")
    runs.set_delivery("job_1", PERIOD, "emp_001", "sent")
    assert runs.begin_delivery("job_1", PERIOD, "emp_001") == "sent"


def test_a_failed_send_reset_to_pending_can_be_tried_again(runs):
    runs.begin_delivery("job_1", PERIOD, "emp_001")
    runs.set_delivery("job_1", PERIOD, "emp_001", "pending")
    assert runs.begin_delivery("job_1", PERIOD, "emp_001") == "go"
