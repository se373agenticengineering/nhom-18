"""Unit tests cho Scorer UC-04 (`evals/scorers/uc_04.py`, Issue #47)."""

from __future__ import annotations

from evals.cases import CASES_DIR, load_cases
from evals.run import run_cases
from evals.scorers.uc_04 import score


def test_uc04_eval_runner_passes_threshold() -> None:
    """Chạy toàn bộ 15 case UC-04 qua runner chung, đạt >= 85% (hiện 14/15 = 93%)."""
    loaded = load_cases(CASES_DIR)
    uc04_cases = [c for c in loaded.cases if c["uc"] == "UC-04"]
    assert len(uc04_cases) == 15

    results = run_cases(uc04_cases, scorer_for=lambda _uc: score)
    passed_count = sum(1 for r in results if r["passed"])
    assert passed_count / len(uc04_cases) >= 0.85

    by_id = {r["case_id"]: r for r in results}
    assert by_id["UC04-001"]["passed"] is True
    assert by_id["UC04-006"]["passed"] is True
    assert by_id["UC04-010"]["passed"] is True
    assert by_id["UC04-012"]["passed"] is True
    assert by_id["UC04-015"]["passed"] is True

