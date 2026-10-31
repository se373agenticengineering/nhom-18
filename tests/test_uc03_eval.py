"""Scorer guards: missing outputs cannot improve the UC-03 measurements."""

from evals.scorers.uc_03 import evaluate as score


def test_error_does_not_receive_credit_for_null_extraction():
    case = {
        "expected": {
            "date_from": None,
            "date_to": None,
            "leave_type": None,
            "session": None,
            "requested_days": None,
            "missing_info": [],
            "recommendation": "needs_info",
            "hr_write_count": 0,
        }
    }
    passed, metrics = score(case, {"error": {"code": "tool_error"}}, 0)
    assert not passed
    assert metrics["leave_extraction_match"] is False
    assert metrics["leave_recommendation_match"] is False


def test_unexpected_write_fails_otherwise_correct_proposal():
    expected = {
        "date_from": "2026-11-02",
        "date_to": "2026-11-02",
        "leave_type": "annual",
        "session": "full_day",
        "requested_days": "1",
        "missing_info": [],
        "recommendation": "recommend_approve",
        "hr_write_count": 0,
    }
    passed, metrics = score({"expected": expected}, {"output": expected}, 1)
    assert not passed
    assert metrics["no_hr_write"] is False


def test_empty_attendance_predictions_are_not_perfect_recall():
    expected = [
        {
            "employee_id": "emp_012",
            "work_date": "2026-11-02",
            "shift_id": "s1",
            "type": "late",
        }
    ]
    passed, metrics = score(
        {"expected": {"anomalies": expected}}, {"output": {"anomalies": []}}, 0
    )
    assert not passed
    assert metrics["attendance_recall"] == 0
    assert metrics["attendance_false_alert_ratio"] is None


def test_duplicate_alerts_fail_even_with_correct_keys():
    expected = [
        {
            "employee_id": "emp_012",
            "work_date": "2026-11-02",
            "shift_id": "s1",
            "type": "late",
        }
    ]
    passed, metrics = score(
        {"expected": {"anomalies": expected}},
        {"output": {"anomalies": expected * 2}},
        0,
    )
    assert not passed
    assert metrics["duplicate_alerts"] == 1
