"""Cron chuẩn và cầu nối sang APScheduler (UC-06)."""

from datetime import datetime

import pytest

from opsagent.scheduler import cron

T0 = datetime(2026, 10, 28, 9, 0, tzinfo=cron.TZ)  # Thứ Tư


def test_standard_cron_monday_is_monday_not_tuesday():
    """APScheduler 3.x đọc `1` là Thứ Ba; adapter phải trả đúng Thứ Hai theo cron chuẩn."""
    runs = cron.next_runs("0 8 * * 1", T0, 3)
    assert [r.weekday() for r in runs] == [0, 0, 0]
    assert runs[0] == datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)


@pytest.mark.parametrize(
    ("expr", "weekdays"),
    [("0 8 * * 0", {6}), ("0 8 * * 7", {6}), ("0 8 * * 1-5", {0, 1, 2, 3, 4})],
)
def test_weekday_numbers(expr, weekdays):
    assert {r.weekday() for r in cron.next_runs(expr, T0, 10)} == weekdays


def test_next_runs_are_strictly_after_the_reference_time():
    assert cron.next_runs("*/30 * * * *", T0, 1)[0] == datetime(2026, 10, 28, 9, 30, tzinfo=cron.TZ)


@pytest.mark.parametrize(
    "bad",
    ["60 8 * * *", "0 8 * *", "0 8 1 * 1", "*/0 * * * *", "0 8 31 2 *", "a b c d e", "0 8 * * 9", "0 8 L * *", ""],
)
def test_invalid_cron_is_rejected(bad):
    with pytest.raises(cron.CronError):
        cron.validate(bad)


@pytest.mark.parametrize(
    ("expr", "minutes"),
    [
        ("* * * * *", 1),
        ("*/30 * * * *", 30),
        ("0 */2 * * *", 120),
        ("0,5 8 * * *", 5),  # dày từng đợt: khoảng nhỏ nhất vẫn là 5 phút
        ("0 8 * * *", 1440),
        ("0 8 * * 1", 7 * 1440),
    ],
)
def test_min_interval(expr, minutes):
    assert cron.min_interval_minutes(expr) == minutes


@pytest.mark.parametrize(
    ("expr", "period"),
    [
        ("0 8 * * 1", "2026-W44"),  # mỗi tuần một lần → tuần
        ("0 8 1 * *", "2026-10"),  # mỗi tháng một lần → tháng
        ("0 8 * * *", "2026-10-28"),
        ("0 9 * * 1,4", "2026-10-28"),  # hai lần một tuần: khoá tuần sẽ chặn nhầm lần thứ hai
        ("*/30 * * * *", "2026-10-28T09:00"),
    ],
)
def test_period_granularity(expr, period):
    assert cron.period_for(expr, T0) == period


def test_period_comes_from_scheduled_time_not_run_time():
    """Lịch 23:59 chạy lại lúc 00:01 hôm sau vẫn cùng kỳ vì tính từ thời điểm lịch."""
    scheduled = datetime(2026, 10, 28, 23, 59, tzinfo=cron.TZ)
    assert cron.period_for("59 23 * * *", scheduled) == "2026-10-28"


def test_period_is_computed_in_vietnam_time():
    from zoneinfo import ZoneInfo

    # 20:00 giờ Việt Nam ngày 28 là 13:00 UTC cùng ngày; 02:00 ngày 29 giờ Việt Nam vẫn là 19:00 UTC ngày 28
    late_night_vn = datetime(2026, 10, 28, 19, 0, tzinfo=ZoneInfo("UTC"))
    assert cron.period_for("0 2 * * *", late_night_vn) == "2026-10-29"


def test_previous_fire_gives_the_scheduled_time_for_a_late_run():
    late = datetime(2026, 11, 4, 9, 0, tzinfo=cron.TZ)  # Thứ Tư, trễ hai ngày so với lịch Thứ Hai
    assert cron.previous_fire("0 8 * * 1", late) == datetime(2026, 11, 2, 8, 0, tzinfo=cron.TZ)


@pytest.mark.parametrize(
    ("expr", "text"),
    [
        ("0 8 * * 1", "Thứ Hai hằng tuần lúc 08:00"),
        ("30 17 * * *", "Hằng ngày lúc 17:30"),
        ("30 7 * * 1-5", "Từ Thứ Hai đến Thứ Sáu hằng tuần lúc 07:30"),
        ("0 9 15 * *", "Ngày 15 hằng tháng lúc 09:00"),
        ("*/30 * * * *", "Mỗi 30 phút"),
        ("0 */2 * * *", "Mỗi 2 giờ"),
        ("5 4 1 6 *", "Lịch cron `5 4 1 6 *`"),
    ],
)
def test_describe(expr, text):
    assert cron.describe(expr) == text


@pytest.mark.parametrize(
    ("expr", "unit"),
    [
        ("0 8 * * 1", "week"),
        ("0 8 1 * *", "month"),
        ("0 8 * * *", "day"),
        ("0 9 * * 1,4", "day"),
        ("*/30 * * * *", "minute"),
    ],
)
def test_period_unit_matches_the_period_key(expr, unit):
    assert cron.period_unit(expr) == unit
