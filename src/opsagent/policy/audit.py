"""Audit log append-only có hash chain (contracts §7).

Chỉ module này được ghi `audit/audit.jsonl`; agent không có đường ghi trực tiếp.
`hash = sha256(prev_hash + dòng hiện tại)`, dòng hiện tại là JSON chuẩn hoá (khoá sắp xếp)
của bản ghi không gồm `hash`. Thư mục đổi được qua `OPSAGENT_AUDIT_DIR`.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
DECISIONS = ("allow", "deny")

_lock = threading.Lock()


def audit_path() -> Path:
    return Path(os.environ.get("OPSAGENT_AUDIT_DIR", "audit")) / "audit.jsonl"


def _canonical(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_hash(record: dict[str, Any]) -> str:
    return hashlib.sha256((record["prev_hash"] + _canonical(record)).encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    if not path.exists():
        return GENESIS_HASH
    last = ""
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                last = line
    return json.loads(last)["hash"] if last else GENESIS_HASH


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
    path: Path | str | None = None,
) -> dict[str, Any]:
    """Ghi thêm 1 dòng audit, trả về bản ghi đã ghi (kèm `prev_hash`, `hash`)."""
    if decision not in DECISIONS:
        raise ValueError(f"decision không hợp lệ: {decision!r}, chọn một trong {DECISIONS}")
    target = Path(path) if path is not None else audit_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "run_id": run_id,
            "user_id": user_id,
            "agent": agent,
            "tool": tool,
            "resource": resource,
            "action": action,
            "decision": decision,
            "reason": reason,
            "prev_hash": _last_hash(target),
        }
        record["hash"] = compute_hash(record)
        with target.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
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
    if not target.exists():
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
    return VerifyResult(ok=True, lines=count)
