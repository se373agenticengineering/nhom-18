"""Audit log append-only có hash chain (contracts §7).

Chỉ module này được ghi `audit/audit.jsonl`; agent không có đường ghi trực tiếp.
`hash = sha256(prev_hash + dòng hiện tại)`, dòng hiện tại là JSON chuẩn hoá (khoá sắp xếp)
của bản ghi không gồm `hash`. Thư mục đổi được qua `OPSAGENT_AUDIT_DIR`.

Ghi an toàn giữa nhiều tiến trình nhờ khoá file `audit.jsonl.lock`. File `audit.jsonl.head` lưu
số dòng và hash cuối để `verify` phát hiện việc cắt bớt dòng ở cuối (chuỗi hash một mình không
thấy được). Người sửa cả hai file cùng lúc thì vẫn qua mặt được; muốn chặn hẳn cần lưu head
ở nơi agent không ghi tới.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

GENESIS_HASH = "0" * 64
DECISIONS = ("allow", "deny")
# Kênh phát sinh việc: người bấm nút (`manual`), trợ lý/orchestrator (`assistant`), lịch chạy (`schedule`).
VIAS = ("manual", "assistant", "schedule")
UNKNOWN_VIA = "unknown"  # dòng cũ không có `via`: không biết do ai, không được gán cho trợ lý

_current_via: ContextVar[str | None] = ContextVar("opsagent_audit_via", default=None)

_lock = threading.Lock()


@contextmanager
def via_context(via: str) -> Iterator[None]:
    """Mọi dòng audit ghi trong khối này mang `via`; dùng ở lớp nhận việc (nút bấm, lịch chạy)."""
    if via not in VIAS:
        raise ValueError(f"via không hợp lệ: {via!r}, chọn một trong {VIAS}")
    token = _current_via.set(via)
    try:
        yield
    finally:
        _current_via.reset(token)


def current_via() -> str | None:
    return _current_via.get()


def record_via(record: dict[str, Any]) -> str:
    return record.get("via") or UNKNOWN_VIA


def audit_path() -> Path:
    return Path(os.environ.get("OPSAGENT_AUDIT_DIR", "audit")) / "audit.jsonl"


def _canonical(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_hash(record: dict[str, Any]) -> str:
    return hashlib.sha256((record["prev_hash"] + _canonical(record)).encode("utf-8")).hexdigest()


_TAIL_BYTES = 64 * 1024


def _head_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Khoá loại trừ giữa các luồng và các tiến trình."""
    with _lock:
        with path.with_name(path.name + ".lock").open("a+b") as f:
            if os.name == "nt":
                import msvcrt

                while True:
                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.01)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(f, fcntl.LOCK_UN)


def _last_line(path: Path) -> str:
    """Dòng cuối không rỗng; chỉ đọc đuôi file, quét cả file khi dòng dài hơn đuôi."""
    size = path.stat().st_size
    with path.open("rb") as f:
        f.seek(max(0, size - _TAIL_BYTES))
        lines = [x for x in f.read().splitlines() if x.strip()]
        if len(lines) < 2 and size > _TAIL_BYTES:
            f.seek(0)
            lines = [x for x in f.read().splitlines() if x.strip()]
    return lines[-1].decode("utf-8") if lines else ""


class AuditCorrupt(RuntimeError):
    """Audit log hỏng hoặc lệch `.head`; dừng ghi (fail-closed) cho tới khi người vận hành xử lý."""


def _last_hash(path: Path) -> str:
    if not path.exists():
        return GENESIS_HASH
    last = _last_line(path)
    if not last:
        return GENESIS_HASH
    try:
        return json.loads(last)["hash"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise AuditCorrupt(
            f"dòng cuối của {path.name} không đọc được (ghi dở?); dừng ghi audit, cần kiểm tra thủ công"
        ) from exc


def _count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def _read_head(path: Path) -> dict[str, Any] | None:
    head = _head_path(path)
    if not head.exists():
        return None
    try:
        return json.loads(head.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"lines": -1, "hash": ""}


def append(
    *,
    run_id: str,
    user_id: str | None,
    agent: str | None,
    tool: str,
    resource: str,
    action: str,
    decision: str,
    reason: str = "",
    via: str | None = None,
    path: Path | str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """Ghi thêm 1 dòng audit, trả về bản ghi đã ghi (kèm `prev_hash`, `hash`).

    `via` (hoặc `via_context`) ghi kênh phát sinh việc; không có thì bỏ trường để giữ nguyên định dạng cũ.

    `path` chỉ để test; chạy thật dùng đường dẫn mặc định (một đường ghi duy nhất).
    """
    if decision not in DECISIONS:
        raise ValueError(f"decision không hợp lệ: {decision!r}, chọn một trong {DECISIONS}")
    via = via or current_via()
    if via is not None and via not in VIAS:
        raise ValueError(f"via không hợp lệ: {via!r}, chọn một trong {VIAS}")
    target = Path(path) if path is not None else audit_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(target):
        head = _read_head(target)
        prev_hash = _last_hash(target)
        if head and head["hash"] != (prev_hash if _count_lines(target) else ""):
            raise AuditCorrupt(
                f"{_head_path(target).name} không khớp dòng cuối của {target.name} "
                "(tiến trình chết giữa chừng hoặc file bị sửa); dừng ghi audit, cần kiểm tra thủ công"
            )
        if event_id and target.exists():
            with target.open(encoding="utf-8") as existing:
                for line in existing:
                    if line.strip():
                        record = json.loads(line)
                        if record.get("event_id") == event_id:
                            return record
        count = head["lines"] if head and head["lines"] >= 0 else _count_lines(target)
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "user_id": user_id,
            "agent": agent,
            "tool": tool,
            "resource": resource,
            "action": action,
            "decision": decision,
            "reason": reason,
            "prev_hash": prev_hash,
        }
        if event_id is not None:
            record["event_id"] = event_id
        if via is not None:
            record["via"] = via
        record["hash"] = compute_hash(record)
        with target.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        head_path = _head_path(target)
        tmp = head_path.with_name(head_path.name + ".tmp")
        tmp.write_text(json.dumps({"lines": count + 1, "hash": record["hash"]}), encoding="utf-8")
        os.replace(tmp, head_path)
    return record


@dataclass
class VerifyResult:
    ok: bool
    lines: int
    bad_line: int | None = None  # số dòng (đếm từ 1) đầu tiên bị sửa / đứt chuỗi
    error: str = ""


def verify(path: Path | str | None = None) -> VerifyResult:
    """Duyệt cả chuỗi; dừng ở dòng đầu tiên sai hash hoặc không nối với dòng trước."""
    target = Path(path) if path is not None else audit_path()
    head = _read_head(target)
    if not target.exists():
        if head and head["lines"] > 0:
            return VerifyResult(False, 0, 1, "audit.jsonl bị xoá nhưng audit.jsonl.head còn ghi nhận dòng")
        return VerifyResult(ok=True, lines=0)
    prev = GENESIS_HASH
    count = 0
    with target.open(encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            if not line.strip():
                continue
            count += 1
            try:
                record = json.loads(line)
                stored, linked = record["hash"], record["prev_hash"]
            except (json.JSONDecodeError, KeyError):
                return VerifyResult(False, count, n, "dòng không đọc được")
            if linked != prev:
                return VerifyResult(False, count, n, "prev_hash không khớp dòng trước (xoá / chèn dòng)")
            if compute_hash(record) != stored:
                return VerifyResult(False, count, n, "hash không khớp nội dung (dòng bị sửa)")
            prev = stored
    if head and (head["lines"] != count or head["hash"] != (prev if count else "")):
        if head["lines"] > count:
            return VerifyResult(False, count, count + 1, "file bị cắt bớt dòng ở cuối (ngắn hơn audit.jsonl.head)")
        return VerifyResult(False, count, count, "audit.jsonl.head không khớp dòng cuối")
    return VerifyResult(ok=True, lines=count)


LOCAL_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def day_range(day: date | str, tz: ZoneInfo = LOCAL_TZ) -> tuple[datetime, datetime]:
    """Khoảng [00:00, 24:00) của một ngày theo giờ địa phương (contracts §0), trả về giờ UTC."""
    if isinstance(day, str):
        day = date.fromisoformat(day)
    start = datetime.combine(day, dt_time.min, tzinfo=tz)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def as_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=LOCAL_TZ)  # giờ không kèm múi giờ hiểu là giờ Việt Nam
    return value.astimezone(UTC)


def query(
    *,
    user_id: str | None = None,
    run_id: str | None = None,
    start: datetime | str | None = None,
    end: datetime | str | None = None,
    decision: str | None = None,
    via: str | None = None,
    limit: int | None = None,
    path: Path | str | None = None,
    newest_first: bool = False,
) -> list[dict[str, Any]]:
    """Đọc audit theo bộ lọc (AND), giữ thứ tự ghi; `newest_first` thì đảo lại và `limit` giữ dòng mới nhất.

    Chỉ đọc: module không có hàm xoá hay sửa.

    `start` tính cả biên, `end` không tính (nửa mở). Dòng không đọc được bị bỏ qua ở đây;
    `verify` mới là nơi báo hỏng.
    """
    if decision is not None and decision not in DECISIONS:
        raise ValueError(f"decision không hợp lệ: {decision!r}")
    if via is not None and via not in (*VIAS, UNKNOWN_VIA):
        raise ValueError(f"via không hợp lệ: {via!r}")
    target = Path(path) if path is not None else audit_path()
    if not target.exists():
        return []
    lo = as_utc(start) if start is not None else None
    hi = as_utc(end) if end is not None else None
    out: list[dict[str, Any]] = []
    with target.open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                ts = datetime.fromisoformat(record["ts"]).astimezone(UTC)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
            if user_id is not None and record.get("user_id") != user_id:
                continue
            if run_id is not None and record.get("run_id") != run_id:
                continue
            if decision is not None and record.get("decision") != decision:
                continue
            if via is not None and record_via(record) != via:
                continue
            if (lo is not None and ts < lo) or (hi is not None and ts >= hi):
                continue
            out.append(record)
            if not newest_first and limit is not None and len(out) >= limit:
                break
    return out[::-1][:limit] if newest_first else out
