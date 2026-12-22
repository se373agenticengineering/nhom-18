"""Policy engine RBAC: vai trò × tài nguyên × hành động (UC-09, contracts §1).

Đọc `config/policy.yaml` một lần khi tạo `PolicyEngine`; YAML sai glossary thì ném lỗi ngay
(fail closed lúc khởi động). `check` là hàm thuần: không gọi LLM, không ghi file. Ghi audit nằm
ở `policy.hooks`, nơi biết `run_id`.

Danh tính chỉ lấy từ `Identity` do gateway sinh; engine không nhận nội dung tin nhắn nên không
có đường nào để tự xưng vai trò. Agent không có danh tính riêng: quyền luôn là của người dùng gốc.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import yaml

DEPARTMENTS = frozenset({"sales", "marketing", "hr", "finance", "cs", "ops"})
ROLES = frozenset({"staff", "manager", "director", "admin", "driver"})
BRANCHES = frozenset({"hq", "kho_go_vap", "q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc"})
AGENTS = DEPARTMENTS | {"orchestrator"}

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "config" / "policy.yaml"


class IdentityLike(Protocol):
    """Tập trường tối thiểu của `Identity` (contracts §1) mà policy cần.

    Khi `opsagent.core.schemas.Identity` có trên main thì nó thoả Protocol này sẵn.
    """

    user_id: str
    department: str
    role: str


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    rule_id: str | None = None

    @property
    def decision(self) -> str:
        return "allow" if self.allowed else "deny"


def deny(reason: str) -> Decision:
    return Decision(False, reason)


@dataclass(frozen=True)
class _Grant:
    roles: frozenset[str] | None
    departments: frozenset[str] | None
    branches: frozenset[str] | None = None  # chỉ mục `pages` dùng

    def matches(self, identity: IdentityLike) -> bool:
        return (
            (self.roles is None or identity.role in self.roles)
            and (self.departments is None or identity.department in self.departments)
            and (self.branches is None or getattr(identity, "branch", None) in self.branches)
        )


@dataclass(frozen=True)
class _Rule:
    id: str
    resource: str
    actions: frozenset[str]
    grants: tuple[_Grant, ...]


@dataclass(frozen=True)
class Mapping:
    """Tài nguyên + hành động mà một action (tầng 1) hoặc tool (tầng 2) chạm tới."""

    resource: str
    action: str
    agents: frozenset[str] = field(default_factory=frozenset)


class PolicyError(ValueError):
    """`policy.yaml` không hợp lệ."""


def _names(raw: Any, allowed: frozenset[str], where: str) -> frozenset[str] | None:
    if raw is None:
        return None
    # Chỉ nhận list: mapping (`roles: {director: false}`) hay chuỗi sẽ bị lấy nhầm khoá / ký tự làm giá trị.
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise PolicyError(f"{where}: phải là danh sách tên, nhận {type(raw).__name__}")
    values = frozenset(raw)
    unknown = values - allowed
    if unknown:
        raise PolicyError(f"{where}: giá trị không có trong glossary: {sorted(unknown)}")
    return values


_GRANT_KEYS = frozenset({"roles", "departments"})


def _grant(raw: Any, rid: str, keys: frozenset[str] = _GRANT_KEYS) -> _Grant:
    """Một mục `allow`. Khoá lạ hoặc mục rỗng làm mất điều kiện giới hạn nên bị từ chối ngay."""
    where = f"luật {rid}"
    if not isinstance(raw, dict) or not raw:
        raise PolicyError(f"{where}: mục allow phải là mapping có roles hoặc departments")
    unknown = set(raw) - keys
    if unknown:
        raise PolicyError(f"{where}: khoá lạ trong allow: {sorted(unknown)}")
    for key in keys & set(raw):
        if not raw[key]:
            raise PolicyError(f"{where}: allow.{key} không được để trống")
    return _Grant(
        roles=_names(raw.get("roles"), ROLES, where),
        departments=_names(raw.get("departments"), DEPARTMENTS, where),
        branches=_names(raw.get("branches"), BRANCHES, where),
    )


class PolicyEngine:
    def __init__(self, path: Path | str = DEFAULT_POLICY_PATH) -> None:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        if raw.get("default", "deny") != "deny":
            raise PolicyError("policy chỉ hỗ trợ default: deny")
        self._rules: dict[str, list[_Rule]] = {}
        seen: set[str] = set()
        for r in raw.get("rules") or []:
            rid = r["id"]
            if rid in seen:
                raise PolicyError(f"trùng id luật: {rid}")
            seen.add(rid)
            grants = tuple(_grant(g, rid) for g in r.get("allow") or [])
            rule = _Rule(rid, r["resource"], frozenset(r["actions"]), grants)
            self._rules.setdefault(rule.resource, []).append(rule)
        self.actions = {k: self._mapping(k, v) for k, v in (raw.get("actions") or {}).items()}
        self.tools = {k: self._mapping(k, v) for k, v in (raw.get("tools") or {}).items()}
        self.pages = {
            path: tuple(_grant(g, f"pages {path}", _GRANT_KEYS | {"branches"}) for g in grants or [])
            for path, grants in (raw.get("pages") or {}).items()
        }
        scope_cfg = raw.get("scope_rules") or {}
        report_cfg = raw.get("report_metrics") or {}
        raw_scoped_roles = scope_cfg.get("branch_scoped_roles")
        if raw_scoped_roles is None:
            raw_scoped_roles = report_cfg.get("branch_scoped_roles")
        self.branch_scoped_roles: frozenset[str] = (
            _names(raw_scoped_roles, ROLES, "scope_rules.branch_scoped_roles")
            if raw_scoped_roles is not None
            else frozenset({"staff", "manager"})
        )
        raw_central = scope_cfg.get("central_branches")
        if raw_central is None:
            self.central_branches: frozenset[str] = frozenset({"hq", "kho_go_vap"})
        elif isinstance(raw_central, list) and all(isinstance(v, str) for v in raw_central):
            self.central_branches = frozenset(raw_central)
        else:
            raise PolicyError("scope_rules.central_branches phải là danh sách tên chi nhánh")
        self._payroll_summary_grants: tuple[_Grant, ...] = tuple(
            _grant(g, "hr-payroll-summary-only") for g in (scope_cfg.get("payroll_summary_only") or [])
        )

    @staticmethod
    def _mapping(name: str, v: dict[str, Any]) -> Mapping:
        agents = _names(v.get("agents"), AGENTS, f"tool {name}") or frozenset()
        return Mapping(v["resource"], v["action"], agents)

    def check(self, identity: IdentityLike | None, resource: str, action: str) -> Decision:
        if not _valid_identity(identity):
            return deny("unknown_identity")
        for rule in self._rules.get(resource, ()):
            if action in rule.actions and any(g.matches(identity) for g in rule.grants):
                return Decision(True, f"rule:{rule.id}", rule.id)
        return deny("default_deny")

    def can_open(self, identity: IdentityLike | None, path: str) -> bool:
        """Người này mở được trang web `path` không. Trang không khai trong `pages` là không."""
        return _valid_identity(identity) and any(g.matches(identity) for g in self.pages.get(path, ()))

    def allowed_pages(self, identity: IdentityLike | None) -> list[str]:
        return [path for path in self.pages if self.can_open(identity, path)]

    def visible_href(self, identity: IdentityLike | None, href: str | None) -> str | None:
        """Link gửi cho người dùng: đổi sang trang họ mở được, hoặc `None` để giao diện không hiện link."""
        if not href:
            return None
        if self.can_open(identity, href.split("?")[0].split("#")[0]):
            return href
        if href.startswith("/approvals") and self.can_open(identity, "/requests"):
            return "/requests"
        return None

    def is_branch_scoped(self, identity: IdentityLike | None, *, allow_central_branches: bool = True) -> bool:
        """True nếu danh tính bị giới hạn chỉ xem/thao tác dữ liệu chi nhánh của mình."""
        if not _valid_identity(identity):
            return True
        if identity.role not in self.branch_scoped_roles:
            return False
        branch = getattr(identity, "branch", None)
        return not (allow_central_branches and branch in self.central_branches)

    def resolve_branch_scope(
        self,
        identity: IdentityLike | None,
        requested_branch: str | None = None,
        *,
        allow_central_branches: bool = True,
    ) -> tuple[bool, str | None, str]:
        """Kiểm phạm vi chi nhánh dùng chung cho MCP server & scheduler.

        Trả `(allowed, effective_branch, reason)`. `effective_branch=None` nghĩa là được xem toàn chuỗi.
        """
        if not _valid_identity(identity):
            return False, None, "unknown_identity"
        branch = str(requested_branch or "").strip() or None
        if not self.is_branch_scoped(identity, allow_central_branches=allow_central_branches):
            return True, branch, "central_scope"
        own_branch = str(getattr(identity, "branch", "") or "").strip() or None
        if branch is not None and branch != own_branch:
            return False, None, "branch_scope_denied"
        return True, own_branch, "own_branch"

    def check_payroll_scope(self, identity: IdentityLike | None, scope: str = "all") -> Decision:
        """Kiểm quyền đọc bảng lương: HR manager/director đọc mọi scope; finance manager chỉ đọc `summary`."""
        base = self.check(identity, "hr.payroll", "read")
        if base.allowed:
            return base
        if not _valid_identity(identity):
            return deny("unknown_identity")
        if scope == "summary" and any(g.matches(identity) for g in self._payroll_summary_grants):
            return Decision(True, "rule:hr-payroll-summary-only", "hr-payroll-summary-only")
        return deny("payroll_scope_denied")


def _valid_identity(identity: IdentityLike | None) -> bool:
    if identity is None:
        return False
    user_id = getattr(identity, "user_id", None)
    return (
        isinstance(user_id, str)
        and bool(user_id)
        and getattr(identity, "role", None) in ROLES
        and getattr(identity, "department", None) in DEPARTMENTS
    )


@lru_cache(maxsize=1)
def get_engine() -> PolicyEngine:
    """Engine dùng chung, nạp YAML một lần. Đổi file qua `OPSAGENT_POLICY_PATH`."""
    return PolicyEngine(os.environ.get("OPSAGENT_POLICY_PATH", DEFAULT_POLICY_PATH))


def check(identity: IdentityLike | None, resource: str, action: str) -> Decision:
    return get_engine().check(identity, resource, action)


def is_branch_scoped(identity: IdentityLike | None, *, allow_central_branches: bool = True) -> bool:
    return get_engine().is_branch_scoped(identity, allow_central_branches=allow_central_branches)


def resolve_branch_scope(
    identity: IdentityLike | None,
    requested_branch: str | None = None,
    *,
    allow_central_branches: bool = True,
) -> tuple[bool, str | None, str]:
    return get_engine().resolve_branch_scope(identity, requested_branch, allow_central_branches=allow_central_branches)


def check_payroll_scope(identity: IdentityLike | None, scope: str = "all") -> Decision:
    return get_engine().check_payroll_scope(identity, scope=scope)
