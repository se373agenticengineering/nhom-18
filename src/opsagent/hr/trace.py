"""Append-only local trace and hash-chained audit for the fictional HR demo."""

import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

SENSITIVE = {
    "message",
    "reason",
    "reasons",
    "note",
    "decision_note",
    "email",
    "channel_user_id",
}
AUDIT_LOCK = threading.RLock()


@contextmanager
def audit_file_lock(path, timeout=10.0):
    """Serialize append+hash across processes using a stable lock sentinel."""
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + timeout
        locked = False
        while not locked:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Audit lock acquisition timed out") from exc
                time.sleep(0.005)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def sanitized(value):
    if isinstance(value, dict):
        return {
            k: "[redacted]" if k in SENSITIVE else sanitized(v)
            for k, v in value.items()
        }
    if isinstance(value, (tuple, list)):
        return [sanitized(v) for v in value]
    return value


class Trace:
    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self._lock = AUDIT_LOCK

    def event(
        self, run_id, kind, name, identity=None, input=None, output=None, **extra
    ):
        if (
            not isinstance(run_id, str)
            or not run_id
            or any(
                c
                not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                for c in run_id
            )
        ):
            raise ValueError("Invalid run id")
        who = (
            identity.model_dump() if hasattr(identity, "model_dump") else identity or {}
        )
        now = datetime.now(UTC)
        record = {
            "ts": now.isoformat(),
            "run_id": run_id,
            "span_id": "span_" + uuid4().hex,
            "parent_span_id": None,
            "kind": kind,
            "name": name,
            "agent": "hr",
            "user_id": who.get("user_id"),
            "role": who.get("role"),
            "department": who.get("department"),
            "input": sanitized(input or {}),
            "output": sanitized(output or {}),
            **sanitized(extra),
        }
        directory = self.root_dir / now.strftime("%Y-%m-%d")
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{run_id}.jsonl"
        with self._lock, path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return str(path)

    def audit(self, run_id, identity, tool, decision, reason="", **extra):
        who = (
            identity.model_dump() if hasattr(identity, "model_dump") else identity or {}
        )
        path = self.root_dir / "audit.jsonl"
        with self._lock, audit_file_lock(self.root_dir / "audit.lock"):
            previous = "0" * 64
            if path.exists():
                lines = path.read_text(encoding="utf-8").splitlines()
                if lines:
                    previous = json.loads(lines[-1])["hash"]
            record = {
                "ts": datetime.now(UTC).isoformat(),
                "run_id": run_id,
                "user_id": who.get("user_id"),
                "agent": "hr",
                "tool": tool,
                "resource": "hr.leave" if tool == "update_leave" else "hr.read",
                "action": "write" if tool == "update_leave" else "read",
                "decision": decision,
                "reason": reason,
                "prev_hash": previous,
                **sanitized(extra),
            }
            raw = json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            record["hash"] = hashlib.sha256((previous + raw).encode()).hexdigest()
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return str(path)


TraceWriter = Trace
