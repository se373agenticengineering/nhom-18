"""Hai điểm kiểm quyền của UC-09, mỗi quyết định ghi 1 dòng audit.

- Tầng 1 `check_dispatch`: node `policy_check_dispatch` của orchestrator gọi cho từng `Subtask`.
- Tầng 2 `registry_policy_hook`: trả về callback khớp `PolicyHook` của tool registry (#107),
  `(identity, agent_dept, tool_name) -> (allowed, reason)`, gọi trước khi chạy tool.

Cả hai luôn kiểm bằng `Identity` gốc của người dùng; agent chỉ thu hẹp quyền (allowlist tool),
không bao giờ mở rộng. Ghi audit lỗi thì trả deny (fail closed).

Mỗi tool call chỉ có 1 dòng audit (contracts §7): adapter tầng 2 là nơi ghi. Registry không được
nối thêm `audit_hook` vào `audit.py`. Đường nào đã ghi qua `core.tool_call.traced_tool_call` thì gọi
`check_tool(..., write_audit=False)` rồi truyền `decision` / `reason` sang đó.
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
    except (audit.AuditCorrupt, OSError):
        return deny("audit_unavailable")
    return decision


# Khoá cho thấy lời giao việc đang mang danh tính / vai trò khác người dùng gốc.
_IDENTITY_KEYS = frozenset({"identity", "acting_as", "on_behalf_of", "impersonate", "as_user"})


def _carries_identity(value: Any) -> bool:
    """Tìm khoá danh tính ở mọi cấp của `inputs` (dict lồng, list)."""
    if isinstance(value, dict):
        return any(
            (isinstance(k, str) and k.lower() in _IDENTITY_KEYS) or _carries_identity(v) for k, v in value.items()
        )
    if isinstance(value, list | tuple):
        return any(_carries_identity(v) for v in value)
    return False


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
    if _carries_identity(subtask.inputs or {}):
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
    write_audit: bool = True,
) -> Decision:
    """Tầng 2: tool phải nằm trong allowlist của agent VÀ người dùng gốc có quyền.

    `write_audit=False` chỉ dùng khi bên gọi tự ghi audit qua `traced_tool_call`.
    """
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
    if not write_audit:
        return decision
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
    write_audit: bool = True,
) -> Callable[[IdentityLike, str, str], tuple[bool, str]]:
    """Adapter cho `ToolRegistry.policy_hook`, gắn với `run_id` của run hiện tại.

    `write_audit=False` khi registry đã có `audit_hook` riêng ghi kết quả (tránh 2 dòng audit).
    """

    def hook(identity: IdentityLike, agent: str, tool: str) -> tuple[bool, str]:
        d = check_tool(
            identity, agent, tool, run_id=run_id, engine=engine, audit_path=audit_path, write_audit=write_audit
        )
        return d.allowed, d.reason

    return hook


class DispatchPolicy:
    """Adapter tầng 1 cho router (`build_router(policy_check=...)`).

    Gọi được như `PolicyCheck` 3 tham số; node dispatch ưu tiên `check_subtask` để kiểm cả
    `inputs` (chống mang danh tính) và ghi audit theo `run_id`.
    """

    def __init__(self, *, engine: PolicyEngine | None = None, audit_path: Path | str | None = None) -> None:
        self.engine = engine
        self.audit_path = audit_path

    def check_subtask(self, identity: IdentityLike | None, subtask: SubtaskLike, run_id: str) -> tuple[bool, str]:
        d = check_dispatch(identity, subtask, run_id=run_id, engine=self.engine, audit_path=self.audit_path)
        return d.allowed, d.reason

    def __call__(self, identity: IdentityLike | None, department: str, action: str) -> tuple[bool, str]:
        engine = self.engine or get_engine()
        mapping = engine.actions.get(f"{department}.{action}")
        if mapping is None:
            return False, "unmapped_action"
        d = engine.check(identity, mapping.resource, mapping.action)
        return d.allowed, d.reason


def check_resource(
    identity: IdentityLike | None,
    resource: str,
    action: str,
    *,
    run_id: str,
    tool: str,
    agent: str | None = None,
    engine: PolicyEngine | None = None,
    audit_path: Path | str | None = None,
) -> Decision:
    """Kiểm trực tiếp (tài nguyên, hành động) cho đường không qua agent: nút duyệt, API tra cứu audit.

    `tool` là tên điểm gọi ghi vào audit, ví dụ `api:audit_query`, `approval:finance.payment`.
    """
    engine = engine or get_engine()
    return _audit(
        engine.check(identity, resource, action),
        run_id=run_id,
        identity=identity,
        agent=agent,
        tool=tool,
        resource=resource,
        action=action,
        audit_path=audit_path,
    )
