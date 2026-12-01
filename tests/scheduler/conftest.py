"""Fixture chung cho test UC-06: danh tính, job mẫu và bốn SQLite giả lập đã seed."""

import shutil
from datetime import datetime

import pytest

from opsagent.core.schemas import Identity, ScheduledJob
from opsagent.scheduler import cron
from scripts.seed import main as seed_main

# Thứ Hai 2026-11-02 08:00: kỳ báo cáo là tuần ISO vừa qua 2026-10-26 đến 2026-11-01, nơi seed có đơn hàng.
SCHEDULED = datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)
PERIOD = "2026-W45"
ALL_METRICS = ["revenue_by_branch", "top_items", "stock_below_min", "staff_on_leave", "payables_due"]


def who(user_id, role="manager", department="ops", branch="q1", channel="web"):
    return Identity(
        user_id=user_id,
        department=department,
        role=role,
        branch=branch,
        channel=channel,
        channel_user_id=f"cu-{user_id}",
    )


DIRECTOR = who("emp_001", role="director", branch="hq")
MANAGER = who("emp_011")
STAFF = who("emp_012", role="staff")


def make_job(owner=DIRECTOR, recipients=None, metrics=None, job_id="job_rep01", cron_expr="0 8 * * 1", status="active"):
    return ScheduledJob(
        job_id=job_id,
        owner=owner,
        cron=cron_expr,
        recipients=recipients or [owner.user_id],
        metrics=metrics or ALL_METRICS,
        channel="telegram",
        status=status,
    )


@pytest.fixture(scope="session")
def seeded_dbs(tmp_path_factory):
    """Bốn SQLite giả lập dựng một lần cho cả phiên test; test nào cần sửa thì chép ra thư mục riêng."""
    path = tmp_path_factory.mktemp("seed")
    seed_main(db_dir=path)
    return path


@pytest.fixture
def db_dir(seeded_dbs, tmp_path):
    copy = tmp_path / "db"
    shutil.copytree(seeded_dbs, copy)
    return copy
