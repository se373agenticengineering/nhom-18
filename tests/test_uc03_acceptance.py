"""Independent acceptance checks for write recovery and concurrent application."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from opsagent.hr.schemas import HRFailure
from opsagent.hr.workflow import HRWorkflow

FIXTURES = Path(__file__).resolve().parents[1] / "data/hr"
SUBMITTED = "2026-10-31T09:00:00+07:00"
MESSAGE = "Cho em nghỉ phép năm ngày 02/11/2026."


def identity(user_id="emp_012", role="staff", department="ops", branch="q1"):
    return {
        "user_id": user_id,
        "role": role,
        "department": department,
        "branch": branch,
        "channel": "eval",
        "channel_user_id": "acceptance-" + user_id,
    }


STAFF = identity()
MANAGER = identity("emp_011", "manager")


@pytest.fixture
def workflow(tmp_path):
    value = HRWorkflow(tmp_path, FIXTURES)
    yield value
    value.close()


def test_retryable_write_failure_can_resume_same_approved_request(workflow):
    pending = workflow.review(STAFF, MESSAGE, SUBMITTED, request_approval=True)
    approval_id = pending["approval_id"]
    original = workflow.tools.handlers["update_leave"]

    def temporary_outage(*args, **kwargs):
        raise HRFailure("tool_error", "Injected temporary write outage", True)

    workflow.tools.handlers["update_leave"] = temporary_outage
    failed = workflow.resume(MANAGER, approval_id, "approved")
    assert failed["error"]["retryable"] is True
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "5"
    workflow.tools.handlers["update_leave"] = original
    recovered = workflow.resume(MANAGER, approval_id, "approved")
    assert recovered["error"] is None
    assert recovered["output"]["update_result"]["applied"] is True
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "4"
    again = workflow.resume(MANAGER, approval_id, "approved")
    assert again["error"] is None
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "4"
    with workflow.repository.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 1


def test_concurrent_approved_tool_application_deducts_once(workflow):
    pending = workflow.review(STAFF, MESSAGE, SUBMITTED, request_approval=True)
    approval_id = pending["approval_id"]
    workflow.repository.decide_approval(approval_id, MANAGER, "approved")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(
                lambda _: workflow.repository.apply_leave(approval_id, STAFF), range(4)
            )
        )
    assert all(item["applied"] for item in results)
    assert sum(not item["already_applied"] for item in results) == 1
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "4"
    with workflow.repository.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 1


def test_approved_request_cannot_be_changed_to_rejected(workflow):
    pending = workflow.review(STAFF, MESSAGE, SUBMITTED, request_approval=True)
    approval_id = pending["approval_id"]
    approved = workflow.resume(MANAGER, approval_id, "approved")
    assert approved["error"] is None
    rejected = workflow.resume(MANAGER, approval_id, "rejected")
    assert rejected["error"]["code"] == "validation_failed"
    assert workflow.repository.get_approval(approval_id)["status"] == "approved"
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "4"


def test_unknown_weekday_schedule_is_not_confirmed_as_off_day(workflow):
    result = workflow.review(STAFF, "Cho em nghỉ phép năm ngày 16/11/2026.", SUBMITTED)
    if result.get("error"):
        assert result["error"]["code"] in {
            "not_found",
            "validation_failed",
            "tool_error",
        }
    else:
        assert result["output"]["recommendation"] == "needs_info"
        assert result["output"]["missing_info"]


def test_missing_attendance_source_is_not_reported_as_complete(workflow):
    hr = identity("emp_002", "manager", "hr", "hq")
    result = workflow.attendance(hr, "q1", "2026-11-16", "2026-11-17")
    if result.get("error"):
        assert result["error"]["code"] in {
            "not_found",
            "validation_failed",
            "tool_error",
        }
    else:
        assert result["output"]["incomplete_sources"]
