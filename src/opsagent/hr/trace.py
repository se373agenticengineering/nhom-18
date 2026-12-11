"""UC-03 compatibility facade over the canonical shared trace and audit writers.

No HR-specific serialization or hash implementation lives here. Existing callers
retain their API while every record follows core.trace and policy.audit contracts.
"""

from pathlib import Path

from opsagent.core.trace import Tracer
from opsagent.policy import audit

SENSITIVE = {"message", "reason", "reasons", "note", "decision_note", "email", "channel_user_id"}


def sanitized(value):
    if isinstance(value, dict):
        return {k: "[redacted]" if k in SENSITIVE else sanitized(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitized(v) for v in value]
    return value


class HRTracer(Tracer):
    """Retain HR privacy on shared loop spans, including provider exception text."""

    def span(self, **record):
        safe = sanitized(record)
        for field in ("error", "traceback"):
            if field in safe:
                safe[field] = "[redacted]"
        if safe.get("stop_reason") == "error":
            safe["output"] = {"error": "HR harness failed; details redacted."}
        super().span(**safe)


class Trace:
    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def tracer(self, run_id, identity=None):
        who = identity.model_dump() if hasattr(identity, "model_dump") else identity or {}
        return HRTracer(
            run_id,
            root=self.root_dir,
            user_id=who.get("user_id"),
            role=who.get("role"),
            department=who.get("department"),
        )

    def event(self, run_id, kind, name, identity=None, input=None, output=None, **extra):
        tracer = self.tracer(run_id, identity)
        tracer.span(
            kind=kind,
            name=name,
            agent="hr",
            input=sanitized(input or {}),
            output=sanitized(output or {}),
            **sanitized(extra),
        )
        return str(tracer.path)

    def audit(self, run_id, identity, tool, decision, reason="", **extra):
        who = identity.model_dump() if hasattr(identity, "model_dump") else identity or {}
        # Shared audit supports allow/deny; failures are deny with their reason code.
        fields = dict(
            run_id=run_id,
            user_id=who.get("user_id"),
            agent="hr",
            tool=tool,
            resource=extra.pop("resource", "hr.leave" if tool == "update_leave" else "hr.read"),
            action=extra.pop("action", "write" if tool == "update_leave" else "read"),
            decision="allow" if decision == "allow" else "deny",
            reason=reason,
        )
        # Ghi cả hai: file HR (trace riêng) và audit tập trung đọc bởi /api/audit (UC-09).
        audit.append(**fields, path=self.root_dir / "audit.jsonl")
        audit.append(**fields)
        if extra:
            self.event(run_id, "policy", tool, identity, output={"decision": decision, **extra})
        return str(self.root_dir / "audit.jsonl")


TraceWriter = Trace
