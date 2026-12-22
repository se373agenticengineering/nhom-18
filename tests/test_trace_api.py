"""Màn hình tra cứu audit và trace (#71): API trace và quyền xem."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.trace_routes import summarize_run
from opsagent.core.trace import Tracer

from .test_hr_api import DemoWorkflow

FIXTURES = Path(__file__).resolve().parents[1] / "data/hr"


def write_run(root, run_id, user_id, role="staff", department="ops", error=False):
    tracer = Tracer(run_id, root=root, user_id=user_id, role=role, department=department)
    with tracer.timed("node", "classify", agent="orchestrator", input={"message": "x"}) as span:
        span.set_output({"route": "sop"})
        with tracer.timed("tool", "kb_search", agent="orchestrator", input={"query": "phép năm"}) as child:
            child.set_output({"hits": 3})
            child.set_usage(100, 20, 0.001)
    if error:
        tracer.span(kind="error", name="dispatch", agent="orchestrator", output={"error": "timeout"})
    return tracer.path.parent.name


@pytest.fixture
def traces(tmp_path):
    root = tmp_path / "traces"
    day = write_run(root, "run_staff", "emp_012")
    write_run(root, "run_manager", "emp_011", role="manager", error=True)
    return root, day


@pytest.fixture
def client(tmp_path, traces):
    app = create_app(
        tmp_path, FIXTURES, workflow_factory=DemoWorkflow, schedule_factory=lambda _dir: None, trace_dir=traces[0]
    )
    with TestClient(app) as test_client:
        yield test_client


def login(client, code):
    assert client.post("/api/login", json={"code": code}).status_code == 200


def test_page_is_served_and_never_uses_innerhtml(client):
    page = client.get("/audit")
    assert page.status_code == 200 and "Nhật ký &amp; trace" in page.text and "innerHTML" not in page.text


def test_login_is_required(client, traces):
    assert client.get("/api/traces", params={"date": traces[1]}).status_code == 401
    assert client.get("/api/traces/run_staff").status_code == 401


def test_director_sees_all_runs_with_summary(client, traces):
    login(client, "giamdoc")
    runs = {r["run_id"]: r for r in client.get("/api/traces", params={"date": traces[1]}).json()["runs"]}
    assert set(runs) == {"run_staff", "run_manager"}
    assert runs["run_manager"]["errors"] == 1 and runs["run_staff"]["errors"] == 0
    assert runs["run_staff"]["tokens_in"] == 100 and runs["run_staff"]["agents"] == ["orchestrator"]
    only = client.get("/api/traces", params={"date": traces[1], "user_id": "emp_011"}).json()["runs"]
    assert [r["run_id"] for r in only] == ["run_manager"]


def test_staff_sees_only_own_runs_and_others_are_404(client, traces):
    login(client, "nhanvien-012")
    runs = client.get("/api/traces", params={"date": traces[1]}).json()["runs"]
    assert [r["run_id"] for r in runs] == ["run_staff"]
    detail = client.get("/api/traces/run_staff").json()
    assert [s["name"] for s in detail["spans"]] == ["classify", "kb_search"]
    assert client.get("/api/traces/run_manager").status_code == 404


def test_bad_or_missing_run_id_is_404_and_empty_day_lists_nothing(client):
    login(client, "giamdoc")
    assert client.get("/api/traces/..%2Fsecret").status_code == 404
    assert client.get("/api/traces/run_khong_co").status_code == 404
    assert client.get("/api/traces", params={"date": "2020-01-01"}).json()["runs"] == []


def test_span_without_user_id_does_not_hide_own_run(client, tmp_path):
    tracer = Tracer("run_mixed", root=tmp_path / "traces", user_id="emp_012", role="staff", department="ops")
    tracer.span(kind="node", name="classify", input={}, output={"ok": True})
    tracer._ctx["user_id"] = None  # span hệ thống không gắn người dùng
    tracer.span(kind="node", name="aggregate", input={}, output={"ok": True})
    login(client, "nhanvien-012")
    assert client.get("/api/traces/run_mixed").status_code == 200
    login(client, "nhanvien-014")
    assert client.get("/api/traces/run_mixed").status_code == 404


def test_audit_page_range_includes_whole_last_day(client):
    page = client.get("/audit").text
    assert "T23:59:59" not in page and "nextDay(aTo.value)" in page


def test_assistant_run_writes_trace_readable_by_trace_api(tmp_path):
    from scripts.seed import seed
    from tests.support.rule_llm import RuleBasedDemoLLM

    db_dir = tmp_path / "var"
    seed(output=db_dir)
    trace_dir = tmp_path / "traces"
    app = create_app(
        tmp_path / "uc03",
        FIXTURES,
        workflow_factory=DemoWorkflow,
        schedule_factory=lambda _dir: None,
        db_dir=db_dir,
        trace_dir=trace_dir,
        llm=RuleBasedDemoLLM(),
    )
    with TestClient(app) as tc:
        r_login = tc.post("/api/login", json={"code": "giamdoc"})
        assert r_login.status_code == 200
        csrf = r_login.json()["csrf_token"]
        r_start = tc.post(
            "/api/assistant/runs",
            json={"message": "tôi có đơn nào cần duyệt k"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_start.status_code == 202
        run_id = r_start.json()["run_id"]
        # Đợi stream SSE hoàn tất run
        assert tc.get(f"/api/assistant/runs/{run_id}/events").status_code == 200

        # Bấm xem chi tiết trace ngay trên /api/traces/{run_id} phải trả 200 kèm đủ span
        r_trace = tc.get(f"/api/traces/{run_id}")
        assert r_trace.status_code == 200
        body = r_trace.json()
        names = [s["name"] for s in body["spans"]]
        assert "uc01.classify" in names
        assert any(n.startswith("agent:ops.list_approvals") for n in names)
        assert "uc01.route:single" in names


def test_summarize_run_ignores_null_error():
    """`SubtaskResult` thành công luôn có khoá `error: null`; chỉ đếm span có lỗi thật."""
    ts = "2026-10-28T08:00:00+07:00"
    done = {"ts": ts, "kind": "node", "output": {"status": "done", "error": None}}
    denied = {"ts": ts, "kind": "node", "output": {"status": "failed", "error": {"code": "policy_denied"}}}
    raised = {"ts": ts, "kind": "error", "output": None}

    assert summarize_run("run_ok", [done, done, done])["errors"] == 0
    assert summarize_run("run_mixed", [done, denied, raised])["errors"] == 2
