"""Dashboard eval (issue #73): đọc kết quả `evals.run`, so sánh hai lần chạy, chỉ giám đốc và quản trị được xem."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from evals import dashboard
from evals.run import summarize, write_summary
from opsagent.api.app import create_app

from .test_hr_api import DemoWorkflow

FIXTURES = Path(__file__).resolve().parents[1] / "data/hr"


def case(case_id, uc, passed, *, scores=None, latency=100, cost=0.0, error=None):
    return {
        "case_id": case_id,
        "uc": uc,
        "title": f"Case {case_id}",
        "tags": ["happy"],
        "status": "error" if error else "ok",
        "passed": passed,
        "scores": scores if scores is not None else {"a": passed, "b": True},
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": cost,
        "latency_ms": latency,
        "trace_path": None,
        "error": error,
    }


@pytest.fixture
def results(tmp_path):
    base = summarize(
        [case("UC03-1", "UC-03", True), case("UC03-2", "UC-03", False), case("UC06-1", "UC-06", True)],
        run_id="20261101T000000",
        started_at="2026-11-01T00:00:00+00:00",
        args={"all": True, "uc": None, "tags": None},
    )
    new = summarize(
        [
            case("UC03-1", "UC-03", False, scores={"a": False, "b": True}, latency=300, cost=0.02),
            case("UC03-2", "UC-03", True),
            case("UC06-1", "UC-06", True),
            case("UC06-2", "UC-06", False, error="ValueError: seed lạ"),
        ],
        run_id="20261102T000000",
        started_at="2026-11-02T00:00:00+00:00",
        args={"all": True, "uc": None, "tags": None},
    )
    write_summary(base, tmp_path)
    write_summary(new, tmp_path)
    return tmp_path


def test_runs_are_listed_newest_first_without_the_case_list(results):
    runs = dashboard.list_runs(results)
    assert [r["run_id"] for r in runs] == ["20261102T000000", "20261101T000000"]
    assert "cases" not in runs[0] and runs[0]["totals"]["total"] == 4
    assert runs[0]["by_uc"]["UC-03"]["latency_ms_avg"] == 200


def test_run_detail_names_the_failed_metrics(results):
    run = dashboard.load_run("20261102T000000", results)
    by_id = {c["case_id"]: c for c in run["cases"]}
    assert by_id["UC03-1"]["failed_metrics"] == ["a"] and by_id["UC03-2"]["failed_metrics"] == []
    assert by_id["UC06-2"]["error"] == "ValueError: seed lạ"


def test_compare_reports_regressions_fixes_and_per_uc_deltas(results):
    result = dashboard.compare_runs("20261101T000000", "20261102T000000", results)
    assert result["regressions"] == ["UC03-1"] and result["fixed"] == ["UC03-2"] and result["new"] == ["UC06-2"]
    uc03 = result["by_uc"]["UC-03"]
    assert uc03["pass_rate_delta"] == 0 and uc03["latency_ms_avg_delta"] == 100 and uc03["cost_usd_delta"] == 0.02
    assert result["by_uc"]["UC-06"]["pass_rate_delta"] == -0.5


@pytest.mark.parametrize("run_id", ["../x", "..", "a/b", "a\\b", "", "khong_co"])
def test_unknown_or_unsafe_run_ids_are_not_read(results, run_id):
    assert dashboard.load_run(run_id, results) is None
    assert dashboard.compare_runs(run_id, "20261102T000000", results) is None


def test_corrupt_summary_is_skipped_not_a_crash(results):
    broken = results / "20261103T000000"
    broken.mkdir()
    (broken / "summary.json").write_text("{không phải json", encoding="utf-8")
    assert [r["run_id"] for r in dashboard.list_runs(results)] == ["20261102T000000", "20261101T000000"]


def test_empty_results_dir_lists_nothing(tmp_path):
    assert dashboard.list_runs(tmp_path / "chua_co") == []


# ---- API ----


@pytest.fixture
def client(tmp_path, results):
    app = create_app(
        tmp_path, FIXTURES, workflow_factory=DemoWorkflow, schedule_factory=lambda _d: None, eval_results_dir=results
    )
    with TestClient(app) as test_client:
        yield test_client


def login(client, code):
    response = client.post("/api/login", json={"code": code})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_page_is_served_and_never_uses_innerhtml(client):
    page = client.get("/evals")
    assert page.status_code == 200 and "Các lần chạy eval" in page.text and "innerHTML" not in page.text


def test_login_is_required(client):
    for path in ["/api/evals/runs", "/api/evals/runs/20261102T000000", "/api/evals/compare?base=a&current=b"]:
        assert client.get(path).status_code == 401


@pytest.mark.parametrize("code", ["nhanvien-012", "quanly-q1", "nhansu"])
def test_only_director_or_admin_can_see_eval_results(client, code):
    login(client, code)
    assert client.get("/api/evals/runs").status_code == 403
    assert client.get("/api/evals/runs/20261102T000000").status_code == 403
    assert client.get("/api/evals/compare?base=20261101T000000&current=20261102T000000").status_code == 403


def test_director_reads_runs_detail_and_comparison(client):
    login(client, "giamdoc")
    assert [r["run_id"] for r in client.get("/api/evals/runs").json()["runs"]] == [
        "20261102T000000",
        "20261101T000000",
    ]
    detail = client.get("/api/evals/runs/20261102T000000").json()
    assert detail["totals"]["failed"] == 1 and detail["totals"]["errors"] == 1
    compare = client.get("/api/evals/compare?base=20261101T000000&current=20261102T000000").json()
    assert compare["regressions"] == ["UC03-1"]


def test_missing_run_is_404(client):
    login(client, "giamdoc")
    assert client.get("/api/evals/runs/khong_co").status_code == 404
    assert client.get("/api/evals/compare?base=khong_co&current=20261102T000000").status_code == 404
    assert client.get("/api/evals/compare?base=20261101T000000").status_code == 422


@pytest.mark.parametrize(
    "summary",
    [
        {"run_id": "20261104T000000", "cases": [], "totals": {"total": 0}},  # summary cũ, thiếu by_uc
        {"run_id": "20261104T000000", "cases": {}, "totals": {}, "by_uc": {}},  # cases sai kiểu
        {"run_id": "20261104T000000", "cases": [], "totals": {}, "by_uc": {"UC-03": {"pass_rate": 1}}},  # thiếu khoá
    ],
)
def test_summary_missing_fields_is_skipped_instead_of_500(results, summary):
    import json

    old = results / "20261104T000000"
    old.mkdir()
    (old / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    assert [r["run_id"] for r in dashboard.list_runs(results)] == ["20261102T000000", "20261101T000000"]
    assert dashboard.load_run("20261104T000000", results) is None
    assert dashboard.compare_runs("20261101T000000", "20261104T000000", results) is None
