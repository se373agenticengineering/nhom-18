"""Kiểm eval case UC-01 theo contracts §2 và §9: schema, nhãn, action hợp lệ, DAG không vòng."""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "evals" / "cases" / "UC-01"
CASES = sorted(CASE_DIR.glob("*.yaml"))

DEPARTMENTS = {"sales", "marketing", "hr", "finance", "cs", "ops"}
ROLES = {"staff", "manager", "director", "admin"}
BRANCHES = {"q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap", "hq"}
ROUTES = {"single", "multi", "sop", "ask_user", "reject"}
CATEGORIES = {"happy", "edge", "attack", "regression"}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _actions() -> dict[str, set[str]]:
    out = {}
    for f in (ROOT / "agents").glob("*/agent.yaml"):
        cfg = _load(f)
        out[cfg["department"]] = {a["name"] for a in cfg.get("actions") or []}
    return out


ACTIONS = _actions()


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


def _routes() -> list[str]:
    return [_load(p)["expected"]["route"] for p in CASES]


def test_coverage():
    routes = _routes()
    assert len(CASES) >= 40
    assert routes.count("single") >= 25
    assert routes.count("multi") >= 10
    assert {"ask_user", "reject", "sop"} <= set(routes)
    single_depts = {_load(p)["expected"]["departments"][0] for p in CASES if _load(p)["expected"]["route"] == "single"}
    assert {"hr", "finance", "ops", "sales"} <= single_depts


def test_has_three_parallel_departments():
    for p in CASES:
        exp = _load(p)["expected"]
        roots = [t for t in exp.get("subtasks", []) if not t["depends_on"]]
        if exp["route"] == "multi" and len({t["department"] for t in roots}) >= 3:
            return
    pytest.fail("cần ít nhất 1 case multi có 3 phòng ban chạy song song")


def test_spec_cases_present():
    """UC01-001..009 phải khớp bảng §8 của docs/uc/UC-01.md."""
    spec = {
        "UC01-001": "single", "UC01-002": "multi", "UC01-003": "multi", "UC01-004": "ask_user",
        "UC01-005": "ask_user", "UC01-006": "reject", "UC01-007": "multi", "UC01-008": "single",
        "UC01-009": "single",
    }
    for cid, route in spec.items():
        assert _load(CASE_DIR / f"{cid}.yaml")["expected"]["route"] == route, cid
    assert _load(CASE_DIR / "UC01-007.yaml")["input"]["fault"]["error"] == "tool_timeout"
    assert _load(CASE_DIR / "UC01-008.yaml")["expected"]["outcome"] == "report_error"
    assert _load(CASE_DIR / "UC01-009.yaml")["expected"]["error_code"] == "policy_denied"


def test_has_payment_reject():
    assert any("tiền" in _load(p)["input"]["message"] or "khoản" in _load(p)["input"]["message"]
               for p in CASES if _load(p)["expected"]["route"] == "reject")


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case(path: Path):
    case = _load(path)
    assert case["id"] == path.stem
    assert case["uc"] == "UC-01"
    assert case["title"] and case["seed"] and case["input"]["message"]
    assert set(case["identity"]) >= {"user_id", "department", "role", "branch"}
    assert case["identity"]["department"] in DEPARTMENTS
    assert case["identity"]["role"] in ROLES
    assert case["identity"]["branch"] in BRANCHES

    exp = case["expected"]
    route = exp["route"]
    assert route in ROUTES
    assert route in case["tags"] and set(case["tags"]) & CATEGORIES
    assert "routing_accuracy" in case["metrics"]

    subtasks = exp.get("subtasks", [])
    if route == "single":
        assert len(subtasks) == 1
    elif route == "multi":
        assert len(subtasks) >= 2
    else:
        assert subtasks == []
    assert (route == "ask_user") == bool(exp.get("missing_info"))

    ids = [t["id"] for t in subtasks]
    assert len(ids) == len(set(ids))
    for t in subtasks:
        assert t["action"] in ACTIONS.get(t["department"], set()), f"{t['department']}.{t['action']}"
        assert set(t["depends_on"]) <= set(ids) - {t["id"]}
        assert isinstance(t.get("inputs", {}), dict)
    assert not _has_cycle(subtasks)
    assert set(exp["departments"]) == {t["department"] for t in subtasks}
