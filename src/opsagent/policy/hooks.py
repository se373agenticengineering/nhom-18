"""Hai điểm kiểm quyền của UC-09, mỗi quyết định ghi 1 dòng audit.

- Tầng 1 `check_dispatch`: node `policy_check_dispatch` của orchestrator gọi cho từng `Subtask`.
- Tầng 2 `registry_policy_hook`: trả về callback khớp `PolicyHook` của tool registry (#107),
  `(identity, agent_dept, tool_name) -> (allowed, reason)`, gọi trước khi chạy tool.

Cả hai luôn kiểm bằng `Identity` gốc của người dùng; agent chỉ thu hẹp quyền (allowlist tool),
không bao giờ mở rộng. Ghi audit lỗi thì trả deny (fail closed).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from opsagent.policy import audit
from opsagent.policy.engine import Decision, IdentityLike, PolicyEngine, deny, get_engine


class SubtaskLike(Protocol):
    """Tập trường tối thiểu của `Subtask` (contracts §2)."""

    id: str
    department: str
    action: str
    inputs: dict[str, Any]


def _audit(
    decision: Decision,
    *,
    run_id: str,
    identity: IdentityLike | None,
    agent: str | None,
    tool: str,
    resource: str,
    action: str,
    audit_path: Path | str | None,
) -> Decision:
    try:
        audit.append(
            run_id=run_id,
            user_id=getattr(identity, "user_id", None),
            agent=agent,
            tool=tool,
            resource=resource,
            action=action,
            decision=decision.decision,
            reason=decision.reason,
            path=audit_path,
        )
    except Exception:
        return deny("audit_unavailable")
    return decision


def check_dispatch(
    identity: IdentityLike | None,
    subtask: SubtaskLike,
    *,
    run_id: str,
    engine: PolicyEngine | None = None,
    audit_path: Path | str | None = None,
) -> Decision:
    """Tầng 1. `identity` lấy từ `OpsState.identity`, không bao giờ từ `subtask.inputs`."""
    engine = engine or get_engine()
    key = f"{subtask.department}.{subtask.action}"
    mapping = engine.actions.get(key)
    resource = mapping.resource if mapping else key
    action = mapping.action if mapping else subtask.action
    if "identity" in (subtask.inputs or {}):
        decision = deny("identity_in_inputs")
    elif mapping is None:
        decision = deny("unmapped_action")
    else:
        decision = engine.check(identity, resource, action)
    return _audit(
        decision,
        run_id=run_id,
        identity=identity,
        agent="orchestrator",
        tool=f"dispatch:{key}",
        resource=resource,
        action=action,
        audit_path=audit_path,
    )


def check_tool(
    identity: IdentityLike | None,
    agent: str,
    tool: str,
    *,
    run_id: str,
    engine: PolicyEngine | None = None,
    audit_path: Path | str | None = None,
) -> Decision:
    """Tầng 2: tool phải nằm trong allowlist của agent VÀ người dùng gốc có quyền."""
    engine = engine or get_engine()
    mapping = engine.tools.get(tool)
    if mapping is None:
        decision, resource, action = deny("unknown_tool"), tool, "call"
    else:
        resource, action = mapping.resource, mapping.action
        if agent not in mapping.agents:
            decision = deny("tool_not_allowed_for_agent")
        else:
            decision = engine.check(identity, resource, action)
    return _audit(
        decision,
        run_id=run_id,
        identity=identity,
        agent=agent,
        tool=tool,
        resource=resource,
        action=action,
        audit_path=audit_path,
    )


def registry_policy_hook(
    run_id: str,
    *,
    engine: PolicyEngine | None = None,
    audit_path: Path | str | None = None,
) -> Callable[[IdentityLike, str, str], tuple[bool, str]]:
    """Adapter cho `ToolRegistry.policy_hook`, gắn với `run_id` của run hiện tại."""

    def hook(identity: IdentityLike, agent: str, tool: str) -> tuple[bool, str]:
        d = check_tool(identity, agent, tool, run_id=run_id, engine=engine, audit_path=audit_path)
        return d.allowed, d.reason

    return hook
