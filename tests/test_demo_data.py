"""Bộ dữ liệu trình diễn: tất định theo ngày, khớp số liệu và đủ bất thường chấm công để rà soát."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest

from opsagent.core.schemas import Identity
from opsagent.hr.workflow import HRWorkflow
from scripts.demo_data import CUSTOMERS, DEALS, SHOPS, build
from scripts.seed import ROOT, load_data, seed

TODAY = date(2026, 12, 22)
HR = Identity(user_id="emp_002", department="hr", role="manager", branch="hq", channel="web", channel_user_id="x")


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    seed(output=out, demo=True, today=TODAY)
    return out


def _rows(path, sql, *args):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(sql, args).fetchall()


def test_same_day_gives_same_data_and_fixture_is_untouched():
    source = load_data(ROOT / "data/company")
    before = repr(source)
    assert build(source, TODAY) == build(source, TODAY)
    assert repr(source) == before


def test_covers_eight_weeks_every_shop_and_all_deal_stages(demo):
    days, last = _rows(demo / "crm.db", "SELECT COUNT(DISTINCT order_date), MAX(order_date) FROM orders")[0]
    assert (days, last) == (57, TODAY.isoformat())
    assert {r[0] for r in _rows(demo / "crm.db", "SELECT DISTINCT branch FROM orders")} == set(SHOPS)
    assert {r[0] for r in _rows(demo / "crm.db", "SELECT stage FROM sales_deals")} == {d[1] for d in DEALS}
    assert len({d[1] for d in DEALS}) == 5
    assert _rows(demo / "crm.db", "SELECT COUNT(*) FROM customers")[0][0] == len(CUSTOMERS)


def test_contacts_are_fictional_and_unique(demo):
    rows = _rows(demo / "crm.db", "SELECT phone, email FROM customers")
    assert all(
        phone.startswith("0900000") and ".example" in email or email.endswith("@example.com") for phone, email in rows
    )
    assert len({r[0] for r in rows}) == len(rows)


def test_attendance_review_finds_planted_anomalies(demo, monkeypatch):
    monkeypatch.setenv("OPSAGENT_TODAY", TODAY.isoformat())
    _, extras = build(load_data(ROOT / "data/company"), TODAY)
    planted = {(x["attendance_id"], x["type"]) for x in extras["planted_attendance"]}
    owner = {
        r[0]: (r[1], r[2])
        for r in _rows(demo / "hr.db", "SELECT attendance_id, employee_id, work_date FROM attendance")
    }
    expected = {(*owner[number], kind) for number, kind in planted}
    flow = HRWorkflow(demo / "uc03", ROOT / "data/hr", company_db=demo / "hr.db")
    found = set()
    start, end = TODAY - timedelta(days=28), TODAY - timedelta(days=1)
    for shop in (*SHOPS, "kho_go_vap"):
        result = flow.attendance(HR, shop, start.isoformat(), end.isoformat())
        assert result["status"] == "done", result
        found |= {(a["employee_id"], a["work_date"], a["type"]) for a in result["output"]["anomalies"]}
    # Bắt đầu từ ngày mai: ca hôm nay có thể đã kết thúc tuỳ giờ chạy test
    tomorrow, last = TODAY + timedelta(days=1), TODAY + timedelta(days=5)
    week = flow.attendance(HR, "q1", tomorrow.isoformat(), last.isoformat())["output"]
    assert week["incomplete_sources"] == []  # ca chưa tới giờ kết thúc không bị coi là thiếu dữ liệu
    hits = found & expected
    assert len(expected) >= 20
    assert len(hits) / len(expected) >= 0.9, sorted(expected - found)
    assert len(found - expected) / max(len(found), 1) <= 0.15, sorted(found - expected)[:10]


def test_blank_today_means_real_date(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_TODAY", "")  # cách viết trong .env khi chạy demo
    seed(output=tmp_path, demo=True, today=TODAY)
    assert _rows(tmp_path / "crm.db", "SELECT MAX(order_date) FROM orders") == [(TODAY.isoformat(),)]


def test_every_shop_has_its_own_stock_transfer_and_demo_accounts(demo):
    from opsagent.api.app import DEMO_CODES

    levels = {
        shop: tuple(_rows(demo / "inventory.db", "SELECT sku, quantity FROM stocks WHERE branch=? ORDER BY sku", shop))
        for shop in SHOPS
    }
    assert all(len(rows) == 8 for rows in levels.values()) and len(set(levels.values())) == len(SHOPS)
    assert any(quantity == 0 for rows in levels.values() for _, quantity in rows)
    assert {r[0] for r in _rows(demo / "inventory.db", "SELECT DISTINCT branch FROM stock_requests")} == set(SHOPS)
    people = {r[0]: r[1:] for r in _rows(demo / "hr.db", "SELECT employee_id, branch, role FROM employees")}
    accounts = {people[e] for e in DEMO_CODES.values() if e in people}
    assert {(shop, role) for shop in SHOPS for role in ("manager", "staff")} <= accounts
