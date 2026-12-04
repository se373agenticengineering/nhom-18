"""Cron chuẩn 5 trường và cầu nối sang trigger của APScheduler (UC-06, contracts §8).

Hệ thống lưu và chấm cron theo chuẩn: `0` và `7` là Chủ nhật, `1` là Thứ Hai.
APScheduler 3.x đánh số thứ trong tuần lệch một ngày (`CronTrigger.from_crontab("0 8 * * 1")` chạy vào
Thứ Ba), nên `to_trigger` đổi trường thứ sang tên (`mon`…`sun`) trước khi dựng trigger.
Mọi hàm ở đây thuần tuý, không đụng DB hay LLM: cron do LLM sinh ra luôn đi qua `validate` bằng code.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import islice
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DOW_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
DOW_VN = ("Chủ nhật", "Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy")

_FIELD_RE = re.compile(r"^[0-9*/,\-]+$")
_STEP_RE = re.compile(r"^\*/(\d+)$")
_ANCHOR = datetime(2026, 1, 1, tzinfo=TZ)  # điểm neo cố định để đo khoảng cách giữa các lần chạy
_SAMPLE = 120


class CronError(ValueError):
    """Cron sai cú pháp, ngoài miền giá trị, hoặc dạng hệ thống không hỗ trợ."""


def split(cron: str) -> list[str]:
    parts = cron.split()
    if len(parts) != 5:
        raise CronError(f"cron phải có đúng 5 trường, nhận {len(parts)}")
    for part in parts:
        if not _FIELD_RE.match(part):
            raise CronError(f"trường cron không hợp lệ: {part!r}")
    return parts


def expand_dow(field: str) -> list[int]:
    """Trường thứ trong tuần theo cron chuẩn → danh sách 0..6 (0 = Chủ nhật), đã bỏ trùng và sắp xếp."""
    days: set[int] = set()
    for part in field.split(","):
        base, _, step_text = part.partition("/")
        if step_text and not step_text.isdigit():
            raise CronError(f"bước không hợp lệ trong trường thứ: {part!r}")
        step = int(step_text) if step_text else 1
        if step < 1:
            raise CronError("bước của trường thứ phải ≥ 1")
        try:
            if base == "*":
                lo, hi = 0, 6
            elif "-" in base:
                a, b = base.split("-")
                lo, hi = int(a), int(b)
            else:
                lo = int(base)
                hi = 7 if step_text else lo
        except ValueError as exc:
            raise CronError(f"trường thứ không hợp lệ: {part!r}") from exc
        if not (0 <= lo <= 7 and 0 <= hi <= 7) or lo > hi:
            raise CronError(f"thứ trong tuần phải thuộc 0..7 và tăng dần: {part!r}")
        days.update(d % 7 for d in range(lo, hi + 1, step))
    return sorted(days)


def to_trigger(cron: str) -> CronTrigger:
    minute, hour, dom, month, dow = split(cron)
    if dom != "*" and dow != "*":
        raise CronError("không hỗ trợ đồng thời ngày trong tháng và thứ trong tuần")
    names = "*" if dow == "*" else ",".join(DOW_NAMES[d] for d in expand_dow(dow))
    try:
        return CronTrigger(minute=minute, hour=hour, day=dom, month=month, day_of_week=names, timezone=TZ)
    except (ValueError, TypeError, ZeroDivisionError) as exc:
        raise CronError(f"cron không hợp lệ: {exc}") from exc


def _iter_runs(cron: str, after: datetime) -> Iterator[datetime]:
    trigger = to_trigger(cron)
    previous = None
    cursor = after.astimezone(TZ) + timedelta(microseconds=1)
    while (nxt := trigger.get_next_fire_time(previous, cursor)) is not None:
        yield nxt
        previous, cursor = nxt, nxt + timedelta(seconds=1)


def next_runs(cron: str, after: datetime, n: int = 3) -> list[datetime]:
    """`n` lần chạy kế tiếp, tính **sau** `after` (không gồm đúng thời điểm `after`)."""
    return list(islice(_iter_runs(cron, after), n))


def validate(cron: str) -> None:
    """Ném `CronError` nếu cron không dùng được; không có lần chạy nào cũng là lỗi."""
    if not next_runs(cron, _ANCHOR, 1):
        raise CronError("cron không có lần chạy nào")


@lru_cache(maxsize=256)
def gap_stats(cron: str) -> tuple[float, float]:
    """(khoảng cách nhỏ nhất, lớn nhất) giữa hai lần chạy liên tiếp, đơn vị phút.

    Đo trên 120 lần chạy từ một điểm neo cố định, nên cron "dày từng đợt" như `0,5 8 * * *`
    vẫn cho khoảng cách nhỏ nhất đúng (5 phút). Chỉ một lần chạy trong mẫu thì trả (inf, inf).
    """
    times = next_runs(cron, _ANCHOR, _SAMPLE)
    if not times:
        raise CronError("cron không có lần chạy nào")
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:], strict=False)]
    return (min(gaps), max(gaps)) if gaps else (float("inf"), float("inf"))


def min_interval_minutes(cron: str) -> float:
    return gap_stats(cron)[0]


_PERIOD_KEYS = (
    ("month", lambda t: f"{t.year:04d}-{t.month:02d}"),
    ("week", lambda t: "{}-W{:02d}".format(*t.isocalendar()[:2])),
    ("day", lambda t: t.date().isoformat()),
    ("minute", lambda t: t.strftime("%Y-%m-%dT%H:%M")),
)


@lru_cache(maxsize=256)
def _period_kind(cron: str) -> int:
    """Chỉ số của khoá kỳ thô nhất mà hai lần chạy khác nhau không bao giờ trùng khoá."""
    times = next_runs(cron, _ANCHOR, 60)
    for i, (_, key) in enumerate(_PERIOD_KEYS):
        keys = [key(t) for t in times]
        if len(set(keys)) == len(keys):
            return i
    return len(_PERIOD_KEYS) - 1


def period_unit(cron: str) -> str:
    """Đơn vị của kỳ báo cáo: `month`, `week`, `day` hoặc `minute` (cùng quy tắc chọn với `period_for`)."""
    return _PERIOD_KEYS[_period_kind(cron)][0]


def period_for(cron: str, scheduled_for: datetime) -> str:
    """Khoá kỳ (`2026-W44`, `2026-10-29`, `2026-10`, `2026-10-29T08:00`) tính từ **thời điểm lịch**.

    Chọn đơn vị thô nhất mà các lần chạy của cron này không trùng nhau (Thứ Hai hằng tuần → tuần;
    Thứ Hai và Thứ Năm → ngày; mỗi 30 phút → phút), để `job_id:period` không chặn nhầm kỳ kế tiếp.
    Tính theo giờ Việt Nam từ thời điểm lịch chứ không từ lúc chạy, nên chạy lại sau nửa đêm không đổi khoá.
    """
    return _PERIOD_KEYS[_period_kind(cron)][1](scheduled_for.astimezone(TZ))


def previous_fire(cron: str, now: datetime) -> datetime | None:
    """Lần chạy theo lịch gần nhất không muộn hơn `now` (dùng khi chạy bù để lấy đúng thời điểm lịch)."""
    _, longest = gap_stats(cron)
    lookback = timedelta(minutes=(longest if longest != float("inf") else 366 * 24 * 60) * 1.01 + 1)
    latest = None
    for t in _iter_runs(cron, now.astimezone(TZ) - lookback):
        if t > now:
            break
        latest = t
    return latest


def describe(cron: str) -> str:
    """Đọc cron thành câu tiếng Việt để người dùng xác nhận; dạng lạ thì trả lại chính cron."""
    minute, hour, dom, month, dow = split(cron)
    if month == "*":
        step = _STEP_RE.match(minute)
        if dom == dow == hour == "*":
            if minute == "*":
                return "Mỗi phút"
            if step:
                return f"Mỗi {step.group(1)} phút"
        if minute.isdigit() and dom == dow == "*":
            if hour == "*":
                return f"Mỗi giờ, vào phút {int(minute)}"
            hstep = _STEP_RE.match(hour)
            if hstep:
                return f"Mỗi {hstep.group(1)} giờ"
        if minute.isdigit() and hour.isdigit():
            at = f"{int(hour):02d}:{int(minute):02d}"
            if dom == dow == "*":
                return f"Hằng ngày lúc {at}"
            if dow != "*":
                days = expand_dow(dow)
                order = [d for d in (1, 2, 3, 4, 5, 6, 0) if d in days]
                if order == [1, 2, 3, 4, 5]:
                    return f"Từ Thứ Hai đến Thứ Sáu hằng tuần lúc {at}"
                return f"{', '.join(DOW_VN[d] for d in order)} hằng tuần lúc {at}"
            if dom.isdigit():
                return f"Ngày {int(dom)} hằng tháng lúc {at}"
    return f"Lịch cron `{cron}`"
