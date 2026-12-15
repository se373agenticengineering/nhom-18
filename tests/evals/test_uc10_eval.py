"""Kiểm tích hợp bộ eval UC-10 với runner, báo cáo và trace."""

from pathlib import Path

from evals.cases import load_cases
from evals.check_trace_samples import check_file
from evals.run import run_cases


def test_uc10_eval_runs_monthly_cases_and_labeled_benchmark(tmp_path):
    loaded = load_cases(uc="UC-10")
    assert not loaded.errors
    cases = [{**case, "_trace_dir": str(tmp_path)} for case in loaded.cases]
    results = run_cases(cases)

    assert len(results) == 16
    assert all(row["passed"] for row in results), results
    for row in results:
        ok, reason = check_file(Path(row["trace_path"]))
        assert ok, reason
        assert row["latency_ms"] >= 0
    monthly = [row for row in results if row["case_id"] != "UC10-005"]
    benchmark = next(row for row in results if row["case_id"] == "UC10-005")
    assert all(row["tokens_in"] > 0 and row["tokens_out"] > 0 for row in monthly)
    assert benchmark["tokens_in"] == benchmark["tokens_out"] == 0
    assert len(benchmark["scores"]["labels"]) == 10
    assert benchmark["scores"]["detection_rate"] >= 0.8
    assert benchmark["scores"]["label_agreement"] >= 0.8
    by_id = {row["case_id"]: row["scores"] for row in monthly}
    assert by_id["UC10-009"]["initial_labels"] == ["unknown_product"]
    assert by_id["UC10-009"]["final_labels"] == []
    assert by_id["UC10-011"]["initial_labels"] == by_id["UC10-011"]["final_labels"] == ["missing_promotion_citation"]
    assert by_id["UC10-016"]["initial_labels_by_post"] == {
        "1": ["incorrect_event_time"],
        "2": ["missing_promotion_citation"],
    }
    assert by_id["UC10-016"]["final_labels"] == []
