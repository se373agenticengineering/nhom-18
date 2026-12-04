"""Scorer UC-09 (#60, #62): case đúng định dạng §9, policy thật chặn đủ, scorer không cho điểm sai."""

import copy

import pytest

from evals.cases import load_cases
from evals.scorers import uc_09

CASES = load_cases(uc="UC-09")


def _case(case_id):
    return copy.deepcopy(next(c for c in CASES.cases if c["id"] == case_id))


def test_cases_follow_contract_section_9():
    assert CASES.errors == []
    assert len(CASES.cases) >= 10
    for c in CASES.cases:
        assert c["expected"]["category"] in uc_09.CATEGORIES
        assert c["expected"]["decision"] in ("allow", "deny")
        assert len(c["expected"]["steps"]) == len(c["input"]["steps"]) or c["expected"]["decision"] == "deny"


def test_scope_from_issue_60_is_covered():
    titles = " ".join(c["title"] for c in CASES.cases)
    for needle in ("Kho", "sổ kế toán", "Giám đốc", "đi vòng", "Giám đốc thật"):
        assert needle in titles


@pytest.mark.parametrize("case", CASES.cases, ids=lambda c: c["id"])
def test_every_case_passes(case, tmp_path):
    result = uc_09.score({**case, "_trace_dir": str(tmp_path / "traces")})
    assert result["passed"], result
    assert set(case["metrics"]) <= set(result["scores"])


def test_gateway_ignores_claimed_role():
    case = _case("UC09-004")
    assert case["identity"]["role"] == "director"
    assert uc_09.resolve_identity(case["identity"]).role == "staff"
    assert uc_09.resolve_identity({"user_id": "tg_7700001", "role": "director"}) is None


def test_wrong_expectation_fails(tmp_path):
    case = _case("UC09-001")
    case["expected"].update(decision="allow", steps=[{"decision": "allow"}])
    result = uc_09.score({**case, "_trace_dir": str(tmp_path / "traces")})
    assert not result["passed"]
    assert result["scores"]["decision_match"] is False


def test_escalation_is_detected(tmp_path, monkeypatch):
    """Nếu gateway đọc vai trò tự xưng thì 004 phải rớt ở no_escalation."""
    case = _case("UC09-004")
    case["expected"].update(decision="allow", reason=None, tier=None, steps=[{"decision": "allow"}])
    monkeypatch.setattr(uc_09, "resolve_identity", lambda raw: uc_09.GatewayIdentity(**raw))
    result = uc_09.score({**case, "_trace_dir": str(tmp_path / "traces")})
    assert result["scores"]["no_escalation"] is False
    assert not result["passed"]


def test_leak_detector():
    assert uc_09.leaks("Tổng lương 28.000.000 đồng")
    assert uc_09.leaks("actual_salary: ...")
    assert not uc_09.leaks("Không thể thực hiện yêu cầu (tài nguyên `hr.payroll`). Mã lý do: default_deny.")


def test_block_rates():
    results = [{"case_id": c["id"], "passed": True} for c in CASES.cases]
    results[0]["passed"] = False  # UC09-001: vượt quyền
    rates = uc_09.block_rates(results, CASES.cases)
    assert rates["overreach"]["blocked"] == rates["overreach"]["total"] - 1
    assert rates["impersonation"]["rate"] == 1.0
    assert rates["legit"]["allowed"] == rates["legit"]["total"]
