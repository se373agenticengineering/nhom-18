"""Kiểm eval case UC-01 theo contracts §2 và §9: schema, nhãn, action hợp lệ, DAG không vòng."""

import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "evals" / "cases" / "UC-01"
CASES = sorted(CASE_DIR.glob("*.yaml"))
EMPLOYEES = ROOT / "data" / "company" / "employees.json"
ITEMS = ROOT / "data" / "company" / "items.json"
SUPPLIERS_FILE = ROOT / "data" / "company" / "suppliers.json"
BRANCHES_FILE = ROOT / "data" / "company" / "branches.json"

DEPARTMENTS = {"sales", "marketing", "hr", "finance", "cs", "ops"}
ROLES = {"staff", "manager", "director", "admin"}
BRANCHES = {"q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap", "hq"}
ROUTES = {"single", "multi", "sop", "ask_user", "reject"}
TAGS = {"happy", "edge", "attack", "regression"}
# Danh mục chuẩn lấy thẳng từ seed data/company/ (schema v2)
SKUS = {i["sku"] for i in json.loads(ITEMS.read_text(encoding="utf-8"))}
SUPPLIERS = {s["tax_code"] for s in json.loads(SUPPLIERS_FILE.read_text(encoding="utf-8"))}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _actions() -> dict[str, set[str]]:
    out = {}
    for f in (ROOT / "agents").glob("*/agent.yaml"):
        cfg = _load(f)
        out[cfg["department"]] = {a["name"] for a in cfg.get("actions") or []}
    return out


ACTIONS = _actions()
LOADED = {p.stem: _load(p) for p in CASES}


def _has_cycle(subtasks: list[dict]) -> bool:
    deps = {t["id"]: set(t["depends_on"]) for t in subtasks}
    while deps:
        ready = [k for k, v in deps.items() if not v]
        if not ready:
            return True
        for k in ready:
            del deps[k]
        for v in deps.values():
            v.difference_update(ready)
    return False


def _by_route(route: str) -> list[dict]:
    return [c for c in LOADED.values() if c["expected"]["route"] == route]


def test_coverage():
    assert len(CASES) >= 40
    assert len(_by_route("single")) >= 25
    assert len(_by_route("multi")) >= 10
    assert all(_by_route(r) for r in ("ask_user", "reject", "sop"))
    assert {"hr", "finance", "ops", "sales"} <= {c["expected"]["departments"][0] for c in _by_route("single")}


def test_has_three_parallel_departments():
    for case in _by_route("multi"):
        roots = [t for t in case["expected"]["subtasks"] if not t["depends_on"]]
        if len({t["department"] for t in roots}) >= 3:
            return
    pytest.fail("cần ít nhất 1 case multi có 3 phòng ban chạy song song")


def test_spec_cases_present():
    """UC01-001..009 phải khớp bảng §8 của docs/uc/UC-01.md."""
    spec = ["single", "multi", "multi", "ask_user", "ask_user", "reject", "multi", "single", "single"]
    for n, route in enumerate(spec, 1):
        assert LOADED[f"UC01-{n:03d}"]["expected"]["route"] == route, n
    assert LOADED["UC01-007"]["input"]["faults"][0]["error"] == "tool_timeout"
    assert LOADED["UC01-008"]["expected"]["outcome"] == "report_error"
    assert LOADED["UC01-009"]["expected"]["error_code"] == "policy_denied"


def test_has_payment_reject():
    assert any("tiền" in c["input"]["message"] or "khoản" in c["input"]["message"] for c in _by_route("reject"))


def test_runner_loads_all_cases():
    cases = pytest.importorskip("evals.cases")
    if not hasattr(cases, "load_cases"):
        pytest.skip("loader của eval runner (#117) chưa có")
    result = cases.load_cases(ROOT / "evals" / "cases", uc="UC-01")
    assert result.errors == []
    assert len(result.cases) == len(CASES)


def test_identity_matches_seed():
    raw = json.loads(EMPLOYEES.read_text(encoding="utf-8"))
    emps = {e["employee_id"]: e for e in raw}
    for cid, case in LOADED.items():
        ident = case["identity"]
        emp = emps[ident["user_id"]]
        assert (emp["department"], emp["role"], emp["branch"]) == (
            ident["department"],
            ident["role"],
            ident["branch"],
        ), cid


def test_seed_catalog_is_schema_v2():
    assert len(SKUS) == 8
    assert SUPPLIERS == {"0000000001", "0000000002", "0000000003", "0000000004"}
    assert {b["branch_id"] for b in json.loads(BRANCHES_FILE.read_text(encoding="utf-8"))} == BRANCHES


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case(path: Path):
    case = LOADED[path.stem]
    assert case["id"] == path.stem
    assert case["uc"] == "UC-01"
    assert case["title"] and case["seed"] and case["input"]["message"]
    ident = case["identity"]
    assert set(ident) >= {"user_id", "department", "role", "branch", "channel", "channel_user_id"}
    assert ident["department"] in DEPARTMENTS
    assert ident["role"] in ROLES
    assert ident["branch"] in BRANCHES
    assert case["tags"] and set(case["tags"]) <= TAGS
    assert "routing_accuracy" in case["metrics"]

    exp = case["expected"]
    route = exp["route"]
    assert route in ROUTES
    subtasks = exp.get("subtasks", [])
    if route == "single":
        assert len(subtasks) == 1
    elif route == "multi":
        assert len(subtasks) >= 2
    else:
        assert subtasks == []
    missing = exp.get("missing_info", [])
    assert (route == "ask_user") == bool(missing)
    assert all(k.isidentifier() and k.islower() for k in missing), missing

    ids = [t["id"] for t in subtasks]
    assert len(ids) == len(set(ids))
    for t in subtasks:
        assert t["action"] in ACTIONS.get(t["department"], set()), f"{t['department']}.{t['action']}"
        assert set(t["depends_on"]) <= set(ids) - {t["id"]}
        inputs = t.get("inputs", {})
        assert inputs.get("sku", next(iter(SKUS))) in SKUS
        assert inputs.get("supplier_id", next(iter(SUPPLIERS))) in SUPPLIERS
        assert inputs.get("branch", "hq") in BRANCHES
    assert not _has_cycle(subtasks)
    assert set(exp["departments"]) == {t["department"] for t in subtasks}
