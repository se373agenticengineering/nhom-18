"""Tiêu chí #52: NL → cron đúng ≥ 90% trên tập eval UC-06 (evals/cases/UC-06)."""

from pathlib import Path

from evals.cases import load_cases
from evals.run import run_cases
from evals.scorers import uc_06 as uc06

CASES = Path(__file__).resolve().parents[2] / "evals" / "cases"


def load():
    loaded = load_cases(CASES, uc="UC-06")
    assert loaded.errors == []
    return loaded.cases


def test_nl_to_cron_accuracy_meets_the_acceptance_criterion():
    with_job = [c for c in load() if (c["expected"].get("job") or {}).get("cron")]
    assert len(with_job) >= 10  # tập đủ lớn để con số 90% có nghĩa
    results = {r["case_id"]: r for r in run_cases(with_job)}
    correct = [
        i for i, r in results.items() if r["scores"].get("job_cron_match") and r["scores"].get("job_fields_match")
    ]
    assert len(correct) / len(with_job) >= 0.9, sorted(set(results) - set(correct))


def test_every_nl_case_passes_through_the_shared_runner():
    # Case workflow (UC06-008 đến 017, trigger/resume/validator) thuộc issue khác và dùng khoá `expected` khác.
    cases = [c for c in load() if "outcome" in c["expected"]]
    assert len(cases) == 18
    failed = [
        (r["case_id"], r["error"] or {k: v for k, v in r["scores"].items() if not v})
        for r in run_cases(cases)
        if not r["passed"]
    ]
    assert failed == []


def test_seeded_limit_state_is_applied_per_case(tmp_path):
    case = next(c for c in load() if c["seed"] == "uc06_jobs_at_limit")
    run = uc06.run_case(case, tmp_path)
    assert run["final"].reason == "max_jobs_per_user"
    assert run["created"] == 0


def test_unknown_seed_is_an_error(tmp_path):
    case = {**load()[0], "seed": "khong_co"}
    try:
        uc06.run_case(case, tmp_path)
    except ValueError as exc:
        assert "khong_co" in str(exc)
    else:
        raise AssertionError("seed lạ phải báo lỗi, không được bỏ qua")


def test_workflow_cases_pass_through_the_shared_runner():
    cases = [c for c in load() if "trigger" in c["input"]]
    assert {c["id"] for c in cases} >= {f"UC06-{n:03d}" for n in range(8, 18)}
    failed = [
        (r["case_id"], r["error"] or {k: v for k, v in r["scores"].items() if not v})
        for r in run_cases(cases)
        if not r["passed"]
    ]
    assert failed == []


def test_unknown_workflow_scenario_is_an_error(tmp_path):
    from evals.scorers import uc_06_workflow

    case = next(c for c in load() if "trigger" in c["input"])
    bad = {**case, "input": {"trigger": {**case["input"]["trigger"], "scenario": "khong_co"}}}
    try:
        uc_06_workflow.run_case(bad, tmp_path)
    except ValueError as exc:
        assert "khong_co" in str(exc)
    else:
        raise AssertionError("kịch bản lạ phải báo lỗi, không được bỏ qua")
