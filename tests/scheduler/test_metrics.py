"""Nguồn số liệu của báo cáo: cửa sổ dữ liệu, quyền, truy vấn tái lập được (UC-06, issue #53)."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime

import pytest

from opsagent.scheduler import cron
from opsagent.scheduler.metrics import ReportAccess, SourceError, SqliteSources, forward_window, report_window

from .conftest import ALL_METRICS, DIRECTOR, MANAGER, SCHEDULED, STAFF, who


def at(y, m, d, h=8):
    return datetime(y, m, d, h, tzinfo=cron.TZ)


@pytest.mark.parametrize(
    ("unit", "scheduled", "window"),
    [
        ("week", at(2026, 11, 2), (date(2026, 10, 26), date(2026, 11, 1))),  # Thứ Hai → tuần ISO trước
        ("week", at(2026, 11, 4), (date(2026, 10, 26), date(2026, 11, 1))),  # chạy bù giữa tuần vẫn cùng tuần
        ("month", at(2026, 11, 1), (date(2026, 10, 1), date(2026, 10, 31))),
        ("month", at(2026, 1, 1), (date(2025, 12, 1), date(2025, 12, 31))),
        ("day", at(2026, 11, 2), (date(2026, 11, 1), date(2026, 11, 1))),
        ("minute", at(2026, 11, 2), (date(2026, 11, 1), date(2026, 11, 1))),
    ],
)
def test_report_window_is_the_period_that_just_ended(unit, scheduled, window):
    w = report_window(unit, scheduled)
    assert (w.date_from, w.date_to) == window


def test_forward_window_is_seven_days_including_the_scheduled_day():
    w = forward_window(SCHEDULED)
    assert (w.date_from, w.date_to) == (date(2026, 11, 2), date(2026, 11, 8))


def test_window_follows_the_scheduled_time_not_the_wall_clock():
    """Cùng thời điểm lịch thì cùng cửa sổ, dù chạy lúc nào: số liệu tái lập được."""
    assert report_window("week", SCHEDULED) == report_window("week", SCHEDULED.replace(hour=23, minute=59))


def collect(db_dir, metric, owner=DIRECTOR, unit="week", scheduled=SCHEDULED):
    return SqliteSources(db_dir).collect(metric, owner, scheduled, unit)


def test_revenue_matches_the_seed(db_dir):
    section = collect(db_dir, "revenue_by_branch")
    assert section.status == "ok" and section.as_of == "2026-11-02"
    assert section.data["window"] == {"from": "2026-10-26", "to": "2026-11-01"}
    assert section.data["total_orders"] == 15
    assert section.data["total_revenue"] == sum(b["revenue"] for b in section.data["branches"])
    assert all(isinstance(b["revenue"], int) for b in section.data["branches"])  # tiền là int đồng


def test_previous_week_with_no_orders_is_an_empty_section_not_an_error(db_dir):
    section = collect(db_dir, "revenue_by_branch", scheduled=at(2026, 10, 26))  # tuần trước đó seed không có đơn
    assert section.status == "ok"
    assert section.data["branches"] == [] and section.data["total_revenue"] == 0


def test_top_items_are_ranked_by_quantity(db_dir):
    items = collect(db_dir, "top_items").data["items"]
    assert items == sorted(items, key=lambda r: (-r["qty"], -r["revenue"], r["item"]))
    assert len(items) <= 5


def test_stock_below_min_lists_only_items_under_the_threshold(db_dir):
    items = collect(db_dir, "stock_below_min").data["items"]
    assert items and all(i["quantity"] < i["min"] for i in items)


def test_payables_due_uses_the_approximate_due_date(db_dir):
    data = collect(db_dir, "payables_due").data
    assert data["approximate"] is True
    assert data["total_amount"] == sum(i["amount"] for i in data["invoices"])
    assert all("2026-11-02" <= i["due_date"] <= "2026-11-08" for i in data["invoices"])


def test_only_approved_leave_counts_and_the_reason_is_never_read(db_dir):
    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute("UPDATE leave_requests SET status='approved', reason='bí mật riêng tư'")
        conn.commit()
    data = collect(db_dir, "staff_on_leave", scheduled=at(2026, 10, 28)).data  # cửa sổ 28/10 đến 03/11 chứa 30–31/10
    assert [row["employee_id"] for row in data["leaves"]] == ["emp_017"]
    assert "bí mật" not in json.dumps(data, ensure_ascii=False)


def test_pending_leave_is_not_reported(db_dir):
    # seed chỉ có một đơn đang chờ duyệt, rơi đúng cửa sổ này, nhưng chưa duyệt nên không được báo
    assert collect(db_dir, "staff_on_leave", scheduled=at(2026, 10, 28)).data["leaves"] == []


# ---- quyền ----


def test_staff_cannot_see_payables_and_nothing_is_queried(tmp_path):
    section = SqliteSources(tmp_path / "khong_co_db").collect("payables_due", STAFF, SCHEDULED, "week")
    assert section.status == "denied" and section.error.code == "policy_denied"
    assert section.data == {} and section.source_query == ""  # không truy vấn: DB không tồn tại mà vẫn không lỗi


def test_finance_manager_can_see_payables_but_ops_manager_cannot(db_dir):
    finance = who("emp_004", department="finance", branch="hq")
    assert collect(db_dir, "payables_due", owner=finance).status == "ok"
    assert collect(db_dir, "payables_due", owner=MANAGER).status == "denied"


def test_manager_only_sees_their_own_branch_and_director_sees_all(db_dir):
    mine = collect(db_dir, "revenue_by_branch", owner=MANAGER).data["branches"]
    assert {b["branch"] for b in mine} == {"q1"}
    assert len(collect(db_dir, "revenue_by_branch").data["branches"]) > 1
    assert {i["branch"] for i in collect(db_dir, "stock_below_min", owner=MANAGER).data["items"]} <= {"q1"}


def test_unknown_metric_or_missing_rule_is_denied():
    access = ReportAccess({}, frozenset())
    assert not access.can_read("revenue_by_branch", DIRECTOR)


def test_every_metric_has_a_rule_in_policy_yaml():
    access = ReportAccess.load()
    assert all(access.can_read(m, DIRECTOR) for m in ALL_METRICS)


# ---- truy vấn tái lập được và chỉ đọc ----


@pytest.mark.parametrize("metric", ["revenue_by_branch", "stock_below_min", "staff_on_leave", "payables_due"])
def test_source_query_can_be_rerun_independently(db_dir, metric):
    section = collect(db_dir, metric)
    query = json.loads(section.source_query)
    with closing(sqlite3.connect(db_dir / query["db"])) as conn:
        rows = conn.execute(query["sql"], query["params"]).fetchall()
    key = {
        "revenue_by_branch": "branches",
        "stock_below_min": "items",
        "staff_on_leave": "leaves",
        "payables_due": "invoices",
    }[metric]
    assert len(rows) == len(section.data[key])


def test_sources_open_the_databases_read_only(db_dir):
    before = (db_dir / "crm.db").read_bytes()
    collect(db_dir, "revenue_by_branch")
    assert (db_dir / "crm.db").read_bytes() == before


def test_missing_database_is_a_source_error_not_a_crash(tmp_path):
    with pytest.raises(SourceError) as exc:
        SqliteSources(tmp_path).collect("revenue_by_branch", DIRECTOR, SCHEDULED, "week")
    assert exc.value.code == "tool_error" and exc.value.retryable is False
