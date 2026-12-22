from dataclasses import dataclass

import pytest

from opsagent.policy.engine import DEPARTMENTS, PolicyEngine, PolicyError, check, get_engine


@dataclass
class Ident:
    department: str
    role: str
    user_id: str = "emp_001"


ENGINE = PolicyEngine()

# (luật, tài nguyên, hành động, identity được phép, identity bị từ chối)
RULES = [
    ("hr-employee-read", "hr.employee", "read", Ident("ops", "staff"), Ident("hr", "admin")),
    ("hr-leave-self", "hr.leave", "request", Ident("ops", "staff"), None),
    ("hr-leave-approve", "hr.leave", "approve", Ident("sales", "manager"), Ident("hr", "staff")),
    ("hr-schedule-read", "hr.schedule", "read", Ident("sales", "staff"), Ident("hr", "admin")),
    ("hr-payroll-read", "hr.payroll", "read", Ident("hr", "manager"), Ident("sales", "manager")),
    ("hr-employee-create", "hr.employee", "create", Ident("hr", "manager"), Ident("ops", "manager")),
    ("finance-ledger-read", "finance.ledger", "read", Ident("finance", "staff"), Ident("ops", "manager")),
    ("finance-ledger-write", "finance.ledger", "write", Ident("finance", "staff"), Ident("hr", "director")),
    ("finance-invoice-read", "finance.invoice", "read", Ident("hr", "director"), Ident("hr", "manager")),
    ("finance-supplier-read", "finance.supplier", "read", Ident("ops", "manager"), Ident("ops", "staff")),
    ("finance-payment-request", "finance.payment", "request", Ident("finance", "staff"), Ident("ops", "staff")),
    ("finance-payment-approve", "finance.payment", "approve", Ident("hr", "director"), Ident("finance", "manager")),
    ("ops-inventory-read", "ops.inventory", "read", Ident("sales", "staff"), Ident("ops", "admin")),
    ("ops-inventory-request", "ops.inventory", "request", Ident("ops", "manager"), Ident("ops", "staff")),
    ("ops-transfer-read", "ops.transfer", "read", Ident("ops", "driver"), Ident("sales", "staff")),
    ("approval-queue-read", "approval.queue", "read", Ident("ops", "staff"), Ident("ops", "admin")),
    ("sales-crm-read", "sales.crm", "read", Ident("cs", "staff"), Ident("finance", "manager")),
    ("sales-crm-write", "sales.crm", "write", Ident("sales", "staff"), Ident("cs", "staff")),
    ("sales-quote-access", "sales.quote", "read", Ident("sales", "staff"), Ident("ops", "admin")),
    ("sales-quote-access", "sales.quote", "write", Ident("sales", "manager"), Ident("cs", "staff")),
    ("sales-catalog-read", "sales.catalog", "read", Ident("sales", "staff"), Ident("ops", "staff")),
    ("sales-report-read", "sales.report", "read", Ident("sales", "manager"), Ident("finance", "manager")),
    ("cs-inbox-read", "cs.inbox", "read", Ident("cs", "staff"), Ident("sales", "manager")),
    ("cs-case-access", "cs.case", "write", Ident("cs", "manager"), Ident("ops", "admin")),
    ("kb-document-read", "kb.document", "read", Ident("ops", "staff"), None),
    ("orchestrator-chat-use", "orchestrator.chat", "use", Ident("ops", "driver"), Ident("ops", "admin")),
    ("chat-message-send", "chat.message", "send", Ident("ops", "staff"), None),
    ("scheduler-job-create", "scheduler.job", "create", Ident("ops", "manager"), Ident("sales", "staff")),
    (
        "marketing-content-plan-draft",
        "marketing.content_plan",
        "read",
        Ident("marketing", "manager"),
        Ident("sales", "manager"),
    ),
    (
        "marketing-content-plan-draft",
        "marketing.content_plan",
        "create",
        Ident("marketing", "staff"),
        Ident("marketing", "admin"),
    ),
    (
        "marketing-content-plan-director-read",
        "marketing.content_plan",
        "read",
        Ident("ops", "director"),
        Ident("ops", "manager"),
    ),
    (
        "marketing-content-plan-request",
        "marketing.content_plan",
        "request",
        Ident("marketing", "staff"),
        Ident("marketing", "manager"),
    ),
    (
        "marketing-content-plan-approve",
        "marketing.content_plan",
        "approve",
        Ident("marketing", "manager"),
        Ident("marketing", "staff"),
    ),
    ("audit-log-read", "audit.log", "read", Ident("ops", "admin"), Ident("hr", "manager")),
    ("llm-usage-read", "llm.usage", "read", Ident("ops", "admin"), Ident("hr", "manager")),
]


@pytest.mark.parametrize("rule_id,resource,action,ok,bad", RULES, ids=[r[0] for r in RULES])
def test_tung_luat_allow_va_deny(rule_id, resource, action, ok, bad):
    d = ENGINE.check(ok, resource, action)
    assert d.allowed and d.rule_id == rule_id and d.reason == f"rule:{rule_id}"
    if bad is not None:
        d = ENGINE.check(bad, resource, action)
        assert not d.allowed and d.decision == "deny"


def test_moi_luat_trong_yaml_deu_co_test():
    ids = {rule.id for rules in ENGINE._rules.values() for rule in rules}
    assert ids == {r[0] for r in RULES}


@pytest.mark.parametrize(
    "resource,action",
    [("hr.payroll", "write"), ("hr.unknown", "read"), ("finance.payment", "execute"), ("", "")],
)
def test_mac_dinh_deny(resource, action):
    d = ENGINE.check(Ident("hr", "director"), resource, action)
    assert (d.allowed, d.reason) == (False, "default_deny")


@pytest.mark.parametrize(
    "identity",
    [None, Ident("ops", "giam_doc"), Ident("hq", "director"), Ident("ops", "staff", user_id="")],
)
def test_identity_khong_hop_le_bi_tu_choi(identity):
    assert ENGINE.check(identity, "kb.document", "read").reason == "unknown_identity"


def test_admin_khong_co_quyen_du_lieu_nghiep_vu():
    admin = Ident("hr", "admin")
    assert not ENGINE.check(admin, "hr.payroll", "read").allowed
    assert ENGINE.check(admin, "audit.log", "read").allowed


# Spec §4.1: admin chỉ được audit và các dòng "mọi người dùng hợp lệ".
ADMIN_ALLOWED = {("hr.leave", "read"), ("hr.leave", "request"), ("hr.leave", "write")}
ADMIN_ALLOWED |= {("kb.document", "read"), ("chat.message", "send"), ("audit.log", "read"), ("llm.usage", "read")}


@pytest.mark.parametrize("department", sorted(DEPARTMENTS))
def test_admin_khong_khop_luat_chi_loc_theo_phong_ban(department):
    admin = Ident(department, "admin")
    pairs = {(r.resource, a) for rules in ENGINE._rules.values() for r in rules for a in r.actions}
    allowed = {(res, act) for res, act in pairs if ENGINE.check(admin, res, act).allowed}
    assert allowed == ADMIN_ALLOWED


@pytest.mark.parametrize(
    ("department", "resource", "action"),
    [("hr", "hr.employee", "read"), ("finance", "finance.ledger", "write"), ("ops", "ops.inventory", "request")],
)
def test_admin_cua_phong_khong_doc_ghi_du_lieu_phong_do(department, resource, action):
    assert not ENGINE.check(Ident(department, "admin"), resource, action).allowed


def test_check_mac_dinh_dung_engine_chung():
    assert get_engine() is get_engine()
    assert check(Ident("hr", "director"), "hr.payroll", "read").allowed


def _write(tmp_path, text):
    p = tmp_path / "policy.yaml"
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize(
    "text",
    [
        "default: allow\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{roles: [giam_doc]}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{departments: [kho]}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read]}\n  - {id: a, resource: y, actions: [read]}\n",
        "tools:\n  t: {resource: x, action: read, agents: [ke_toan]}\n",
        # mục allow sai dạng làm mất điều kiện giới hạn: phải chặn lúc khởi tạo
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{role: [director]}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{roles: [director], dept: [hr]}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{roles: []}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{departments: []}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [director]}\n",
        # roles / departments / agents phải là list tên, không phải mapping hay chuỗi
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{roles: {director: false}}]}\n",
        "rules:\n  - {id: a, resource: x, actions: [read], allow: [{roles: director}]}\n",
        "tools:\n  t: {resource: x, action: read, agents: {hr: true}}\n",
    ],
)
def test_yaml_sai_thi_khong_khoi_dong(tmp_path, text):
    with pytest.raises(PolicyError):
        PolicyEngine(_write(tmp_path, text))


def test_luat_khong_co_allow_thi_deny(tmp_path):
    engine = PolicyEngine(_write(tmp_path, "rules:\n  - {id: a, resource: x, actions: [read]}\n"))
    assert engine.check(Ident("hr", "director"), "x", "read").reason == "default_deny"


def test_action_tang_1_khop_agent_yaml():
    """Mục `actions` của policy phải trùng catalog action trong agents/*/agent.yaml (#126).

    Lệch tên thì action thật bị chặn nhầm `unmapped_action`, hoặc policy giữ action không ai gọi.
    """
    import yaml

    from opsagent.policy.engine import DEFAULT_POLICY_PATH

    agents_dir = DEFAULT_POLICY_PATH.parents[1] / "agents"
    declared = set()
    for path in agents_dir.glob("*/agent.yaml"):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        declared |= {f"{raw['department']}.{a['name']}" for a in raw.get("actions") or [] if raw.get("department")}
    assert set(PolicyEngine().actions) == declared


def test_scope_rules_branch_and_central_branches():
    from types import SimpleNamespace

    q1_mgr = SimpleNamespace(user_id="emp_011", department="ops", role="manager", branch="q1")
    hq_staff = SimpleNamespace(user_id="emp_005", department="finance", role="staff", branch="hq")
    kho_staff = SimpleNamespace(user_id="emp_009", department="ops", role="staff", branch="kho_go_vap")
    director = SimpleNamespace(user_id="emp_001", department="ops", role="director", branch="hq")

    # Quản lý quán Q1 bị giới hạn chi nhánh: được đọc q1, bị chặn q3
    assert ENGINE.is_branch_scoped(q1_mgr) is True
    assert ENGINE.resolve_branch_scope(q1_mgr, "q1") == (True, "q1", "own_branch")
    assert ENGINE.resolve_branch_scope(q1_mgr, "q3") == (False, None, "branch_scope_denied")
    assert ENGINE.resolve_branch_scope(q1_mgr, None) == (True, "q1", "own_branch")

    # Trụ sở chính (hq), Kho tổng (kho_go_vap) trong central_branches và director được xem liên chi nhánh
    assert ENGINE.is_branch_scoped(hq_staff) is False
    assert ENGINE.resolve_branch_scope(hq_staff, "q3") == (True, "q3", "central_scope")
    assert ENGINE.is_branch_scoped(kho_staff) is False
    assert ENGINE.resolve_branch_scope(kho_staff, None) == (True, None, "central_scope")
    assert ENGINE.is_branch_scoped(director) is False
    assert ENGINE.resolve_branch_scope(director, "q3") == (True, "q3", "central_scope")
