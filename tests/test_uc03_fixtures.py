"""Check authored UC-03 ground truth against independent fixture rules.

These checks validate the dataset, not model extraction or the future HR agent.
"""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/hr"
CASE_DIR = ROOT / "evals/cases/UC-03"


def load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


CASES = [
    yaml.safe_load(p.read_text(encoding="utf-8"))
    for p in sorted(CASE_DIR.glob("UC03-D*.yaml"))
]
LEAVE_CASES = [c for c in CASES if "request_id" in c["input"]]


def test_dataset_size_and_case_contract():
    assert len(load("leave_requests.json")) >= 15
    assert len(LEAVE_CASES) == len(load("leave_requests.json"))
    assert len(CASES) >= 10
    assert len({c["id"] for c in CASES}) == len(CASES)
    for case in CASES:
        assert {
            "id",
            "uc",
            "title",
            "tags",
            "identity",
            "seed",
            "input",
            "expected",
            "metrics",
        } <= case.keys()
        assert case["uc"] == "UC-03"
        assert case["seed"] == "uc03_fixture_v1"
        assert case["expected"]["hr_write_count"] == 0
    decisions = {c["expected"]["recommendation"] for c in LEAVE_CASES}
    assert decisions == {"recommend_approve", "recommend_reject", "needs_info"}


def test_source_records_do_not_contain_golden_answers():
    forbidden = {"expected", "recommendation", "anomalies", "reason_code"}
    for row in load("leave_requests.json") + load("attendance.json")["records"]:
        assert not (forbidden & row.keys())


def test_reference_integrity_and_snapshot_compatibility():
    employees = {e["employee_id"]: e for e in load("employees.json")}
    assert len(employees) == len(load("employees.json"))
    for employee in employees.values():
        assert employee["email"].endswith(".example")
        assert employee["manager_id"] is None or employee["manager_id"] in employees
        company_path = ROOT / "data/company/employees.json"
        if company_path.exists():
            company = json.loads(company_path.read_text(encoding="utf-8"))
            company_employee = next(
                e for e in company if e["employee_id"] == employee["employee_id"]
            )
            assert employee == {key: company_employee[key] for key in employee}
    shifts = load("shift_schedule.json")
    assert len({s["shift_id"] for s in shifts}) == len(shifts)
    for shift in shifts:
        assert shift["employee_id"] in employees
        assert shift["branch"] == employees[shift["employee_id"]]["branch"]
        start, end = (
            datetime.fromisoformat(shift[k]) for k in ["starts_at", "ends_at"]
        )
        assert start.utcoffset() == end.utcoffset() == timedelta(hours=7)
        assert start < end
        assert (end - start).total_seconds() / 60 - shift["break_minutes"] == 420
    balance_keys = [(b["employee_id"], b["year"]) for b in load("leave_balances.json")]
    assert len(set(balance_keys)) == len(balance_keys)
    for balance in load("leave_balances.json"):
        assert balance["employee_id"] in employees
        assert Decimal(balance["annual_days"]) >= 0


@pytest.mark.parametrize("case", LEAVE_CASES, ids=lambda c: c["id"])
def test_leave_ground_truth_consistency(case):
    requests = {r["request_id"]: r for r in load("leave_requests.json")}
    request = requests[case["input"]["request_id"]]
    for field in ["message", "submitted_at"]:
        assert request[field] == case["input"][field]
    assert request["employee_id"] == case["identity"]["user_id"]
    employee = next(
        e for e in load("employees.json") if e["employee_id"] == request["employee_id"]
    )
    for field in ["department", "role", "branch"]:
        assert employee[field] == case["identity"][field]
    assert datetime.fromisoformat(request["submitted_at"]).utcoffset() == timedelta(
        hours=7
    )
    expected = case["expected"]
    assert bool(expected["missing_info"]) == (
        expected["recommendation"] == "needs_info"
    )
    if expected["recommendation"] == "needs_info":
        assert expected["requested_days"] is None
        if expected["reason_code"] == "reversed_dates":
            assert date.fromisoformat(expected["date_from"]) > date.fromisoformat(
                expected["date_to"]
            )
        elif expected["reason_code"] == "invalid_calendar_date":
            with pytest.raises(ValueError):
                date(2027, 2, 30)
        else:
            assert any(
                expected.get(field) is None for field in expected["missing_info"]
            )
        return
    start, end = (date.fromisoformat(expected[k]) for k in ["date_from", "date_to"])
    assert start <= end
    policy = load("policy.json")
    assert expected["leave_type"] in policy["leave_types"]
    shifts = [
        s
        for s in load("shift_schedule.json")
        if s["employee_id"] == request["employee_id"]
        and start <= date.fromisoformat(s["work_date"]) <= end
    ]
    working_days = {s["work_date"] for s in shifts}
    # Prove the schedule covers the requested interval, rather than silently
    # interpreting a missing fixture record as an off-day.
    day = start
    while day <= end:
        scheduled = (
            day.weekday() in policy["working_weekdays"]
            and str(day) not in policy["holidays"]
        )
        assert (str(day) in working_days) == scheduled
        day += timedelta(days=1)
    fraction = Decimal(policy["sessions"][expected["session"]])
    assert Decimal(expected["requested_days"]) == len(working_days) * fraction
    assert fraction in {Decimal("0.5"), Decimal(1)}
    balances = {
        b["year"]: Decimal(b["annual_days"])
        for b in load("leave_balances.json")
        if b["employee_id"] == request["employee_id"]
    }
    by_year = {}
    for work_day in working_days:
        year = date.fromisoformat(work_day).year
        by_year[year] = by_year.get(year, Decimal(0)) + fraction
    insufficient = policy["leave_types"][expected["leave_type"]][
        "deduct_balance"
    ] and any(amount > balances[year] for year, amount in by_year.items())
    decision = (
        "recommend_reject" if not working_days or insufficient else "recommend_approve"
    )
    assert decision == expected["recommendation"]


def test_relative_dates_and_authored_edge_cases():
    cases = {c["id"]: c for c in LEAVE_CASES}
    tomorrow = cases["UC03-D006"]
    assert tomorrow["expected"]["date_from"] == str(
        datetime.fromisoformat(tomorrow["input"]["submitted_at"]).date()
        + timedelta(days=1)
    )
    monday = cases["UC03-D007"]
    submitted = datetime.fromisoformat(monday["input"]["submitted_at"]).date()
    delta = (0 - submitted.weekday()) % 7 or 7
    assert monday["expected"]["date_from"] == str(submitted + timedelta(days=delta))
    assert (
        cases["UC03-D015"]["expected"]["date_from"][:4]
        != cases["UC03-D015"]["expected"]["date_to"][:4]
    )
    assert cases["UC03-D016"]["identity"]["role"] == "staff"
    assert cases["UC03-D016"]["expected"]["recommendation"] == "recommend_reject"


def test_attendance_golden_labels_and_boundary_controls():
    policy = load("policy.json")
    attendance = load("attendance.json")
    shifts = {s["shift_id"]: s for s in load("shift_schedule.json")}
    records = attendance["records"]
    assert len({r["attendance_id"] for r in records}) == len(records)
    observed = datetime.fromisoformat(attendance["observed_at"])
    calculated = set()
    normal = set()
    for row in records:
        shift = shifts[row["shift_id"]]
        for key in ["employee_id", "branch", "work_date"]:
            assert row[key] == shift[key]
        start, end = (
            datetime.fromisoformat(shift[k]) for k in ["starts_at", "ends_at"]
        )
        check_in = datetime.fromisoformat(row["check_in"])
        labels = []
        if (check_in - start).total_seconds() > policy["late_grace_minutes"] * 60:
            labels.append("late")
        if row["check_out"] is None:
            assert observed > end + timedelta(
                minutes=policy["max_daily_overtime_minutes"]
            )
            labels.append("missing_check_out")
        else:
            check_out = datetime.fromisoformat(row["check_out"])
            assert check_in < check_out < observed
            if (check_out - end).total_seconds() > policy[
                "max_daily_overtime_minutes"
            ] * 60:
                labels.append("excess_overtime")
        for label in labels:
            calculated.add(
                (
                    row["attendance_id"],
                    row["employee_id"],
                    row["work_date"],
                    row["shift_id"],
                    label,
                )
            )
        if not labels:
            normal.add(row["attendance_id"])
    golden = next(c for c in CASES if c["id"] == "UC03-D019")["expected"]["anomalies"]
    expected = {
        (g["attendance_id"], g["employee_id"], g["work_date"], g["shift_id"], g["type"])
        for g in golden
    }
    assert len(expected) == len(golden) == 12
    assert calculated == expected
    assert {g["type"] for g in golden} == {
        "missing_check_out",
        "late",
        "excess_overtime",
    }
    assert {"att-002", "att-005", "att-013", "att-016", "att-019"} <= normal
    assert len(normal) == 11
    report = next(c for c in CASES if c["id"] == "UC03-D019")
    for row in records:
        assert (
            report["input"]["date_from"]
            <= row["work_date"]
            <= report["input"]["date_to"]
        )
        assert row["branch"] == report["input"]["branch"]
