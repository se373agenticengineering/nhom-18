"""Trang quản lý job theo lịch (UC-06, issue #72): danh sách, lần chạy, tạm dừng, tiếp tục, xoá và quyền."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.core.schemas import Identity
from opsagent.scheduler import cron
from opsagent.scheduler.service import ScheduleService

from .test_hr_api import DemoWorkflow

FIXTURES = Path(__file__).resolve().parents[1] / "data/hr"
NOW = datetime(2026, 10, 28, 9, 0, tzinfo=cron.TZ)
WEEKLY = "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi"
EVERY_10_MIN = "Mỗi 10 phút gửi báo cáo tồn kho thấp cho tôi"


def identity(user_id, role="manager", department="ops", branch="q1"):
    return Identity(
        user_id=user_id,
        department=department,
        role=role,
        branch=branch,
        channel="web",
        channel_user_id=f"cu-{user_id}",
    )


MANAGER = identity("emp_011")  # khớp mã demo quanly-q1
DIRECTOR = identity("emp_001", role="director", branch="hq")  # khớp mã demo giamdoc


@pytest.fixture
def service(tmp_path):
    return ScheduleService(tmp_path / "sched", audit_path=tmp_path / "audit.jsonl", clock=lambda: NOW)


@pytest.fixture
def client(tmp_path, service):
    app = create_app(tmp_path, FIXTURES, workflow_factory=DemoWorkflow, schedule_factory=lambda _dir: service)
    with TestClient(app) as test_client:
        yield test_client


def login(client, code):
    response = client.post("/api/login", json={"code": code})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def save(service, owner=MANAGER, message=WEEKLY):
    proposal = service.request(owner, message)
    assert proposal.outcome == "needs_confirmation", proposal.message
    return service.confirm(owner, proposal.confirmation_id)


def add_run(service, job, status="sent", period="2026-W44"):
    scheduled = NOW - timedelta(days=2)
    claim = service.runs.claim(job.job_id, period, scheduled, NOW, timedelta(minutes=5))
    service.runs.add_section(claim.run_id, "revenue_by_branch")
    service.runs.begin_delivery(job.job_id, period, job.recipients[0])
    service.runs.set_delivery(job.job_id, period, job.recipients[0], "sent")
    service.runs.finish(claim.run_id, status, NOW, "kênh lỗi" if status == "failed" else None)
    return claim.run_id


def test_page_is_served_and_never_uses_innerhtml(client):
    page = client.get("/jobs")
    assert page.status_code == 200 and "Báo cáo định kỳ" in page.text
    assert "innerHTML" not in page.text


def test_login_is_required(client):
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs/job_x/runs").status_code == 401


def test_owner_sees_own_job_with_schedule_status_and_next_runs(client, service):
    job = save(service).job
    login(client, "quanly-q1")
    [row] = client.get("/api/jobs").json()["jobs"]
    assert row["job_id"] == job.job_id and row["status"] == "active"
    assert row["schedule_text"] == "Thứ Hai hằng tuần lúc 08:00"
    assert row["last_run"] is None and len(row["next_runs"]) == 3
    assert [r["user_id"] for r in row["recipients"]] == ["emp_011"]
    assert len(row["metrics"]) == 5


def test_each_user_sees_only_their_jobs_and_the_director_sees_all(client, service):
    mine = save(service).job
    other = save(service, owner=DIRECTOR, message="Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi").job

    login(client, "quanly-q1")
    assert [j["job_id"] for j in client.get("/api/jobs").json()["jobs"]] == [mine.job_id]
    login(client, "giamdoc")
    assert {j["job_id"] for j in client.get("/api/jobs").json()["jobs"]} == {mine.job_id, other.job_id}
    login(client, "nhanvien-012")
    assert client.get("/api/jobs").json()["jobs"] == []


def test_last_run_and_run_history_show_status_and_deliveries(client, service):
    job = save(service).job
    add_run(service, job, "sent", "2026-W43")
    run_id = add_run(service, job, "failed", "2026-W44")
    login(client, "quanly-q1")

    [row] = client.get("/api/jobs").json()["jobs"]
    assert row["last_run"]["run_id"] == run_id and row["last_run"]["status"] == "failed"
    assert row["last_run"]["error"] == "kênh lỗi"

    runs = client.get(f"/api/jobs/{job.job_id}/runs").json()["runs"]
    assert [r["period"] for r in runs] == ["2026-W44", "2026-W43"]  # mới nhất trước
    assert runs[0]["sections_done"] == ["revenue_by_branch"]
    assert runs[0]["deliveries"] == [{"user_id": "emp_011", "name": runs[0]["deliveries"][0]["name"], "status": "sent"}]


def test_run_history_of_someone_elses_job_is_hidden(client, service):
    job = save(service, owner=DIRECTOR).job
    login(client, "quanly-q1")
    assert client.get(f"/api/jobs/{job.job_id}/runs").status_code == 404
    assert client.get("/api/jobs/job_khong_co/runs").status_code == 404
    login(client, "giamdoc")
    assert client.get(f"/api/jobs/{job.job_id}/runs").status_code == 200


def test_pause_then_resume_changes_the_status(client, service):
    job = save(service).job
    headers = login(client, "quanly-q1")
    assert client.post(f"/api/jobs/{job.job_id}/pause", headers=headers).json()["job"]["status"] == "paused"
    [row] = client.get("/api/jobs").json()["jobs"]
    assert row["status"] == "paused" and row["next_runs"] == []
    assert client.post(f"/api/jobs/{job.job_id}/resume", headers=headers).json()["job"]["status"] == "active"


def test_job_waiting_for_approval_cannot_be_resumed_and_shows_the_approver(client, service):
    job = save(service, message=EVERY_10_MIN).job
    assert job.status == "pending_approval"
    headers = login(client, "quanly-q1")
    [row] = client.get("/api/jobs").json()["jobs"]
    assert row["status"] == "pending_approval" and row["approver"]["user_id"] != "emp_011"
    pause = client.post(f"/api/jobs/{job.job_id}/pause", headers=headers)
    assert pause.status_code == 409 and "chờ duyệt" in pause.json()["detail"]
    assert service.store.get(job.job_id).status == "pending_approval"
    # Gọi thẳng API resume (bỏ qua nút đã bị vô hiệu hoá trên giao diện) cũng không đưa job về active.
    assert client.post(f"/api/jobs/{job.job_id}/resume", headers=headers).status_code == 403
    assert service.store.get(job.job_id).status == "pending_approval"


def test_pending_job_stays_pending_after_pause_resume_attempts(client, service):
    """Chuỗi pause → resume trên job chờ duyệt không được biến nó thành active khi chưa ai duyệt."""
    job = save(service, message=EVERY_10_MIN).job
    headers = login(client, "quanly-q1")
    statuses = [
        client.post(f"/api/jobs/{job.job_id}/{action}", headers=headers).status_code for action in ("pause", "resume")
    ]
    assert statuses == [409, 403]
    [row] = client.get("/api/jobs").json()["jobs"]
    assert row["status"] == "pending_approval" and row["next_runs"] == []


def test_someone_else_cannot_pause_resume_or_delete_the_job(client, service):
    job = save(service).job
    headers = login(client, "nhanvien-012")
    for method, path in [("post", "pause"), ("post", "resume")]:
        assert getattr(client, method)(f"/api/jobs/{job.job_id}/{path}", headers=headers).status_code == 403
    assert client.delete(f"/api/jobs/{job.job_id}", headers=headers).status_code == 403
    assert service.store.get(job.job_id).status == "active"


def test_director_can_delete_any_job(client, service):
    job = save(service).job
    headers = login(client, "giamdoc")
    assert client.delete(f"/api/jobs/{job.job_id}", headers=headers).status_code == 200
    assert service.store.get(job.job_id) is None


def test_changes_need_the_csrf_token(client, service):
    job = save(service).job
    login(client, "quanly-q1")
    assert client.post(f"/api/jobs/{job.job_id}/pause").status_code == 403
    assert client.delete(f"/api/jobs/{job.job_id}").status_code == 403
    assert service.store.get(job.job_id).status == "active"


@pytest.fixture
def run_client(tmp_path, service):
    """App có `db_dir` đã seed để nút "Chạy ngay" dựng được báo cáo thật vào hộp thư web."""
    from scripts.seed import main as seed_main

    db_dir = tmp_path / "db"
    seed_main(db_dir=db_dir)
    app = create_app(
        tmp_path, FIXTURES, workflow_factory=DemoWorkflow, schedule_factory=lambda _dir: service, db_dir=db_dir
    )
    with TestClient(app) as test_client:
        yield test_client


def test_run_now_sends_one_report_to_the_web_inbox_and_does_not_repeat(run_client, service):
    job = save(service).job
    headers = login(run_client, "quanly-q1")
    assert run_client.get("/api/reports/inbox").json() == {"reports": []}

    first = run_client.post(f"/api/jobs/{job.job_id}/run", headers=headers)
    assert first.status_code == 200 and first.json()["status"] == "sent"
    reports = run_client.get("/api/reports/inbox").json()["reports"]
    assert len(reports) == 1 and reports[0]["text"].startswith("Báo cáo định kỳ kỳ ")

    again = run_client.post(f"/api/jobs/{job.job_id}/run", headers=headers).json()
    assert again["status"] == "skipped_duplicate"  # cùng kỳ: không gửi lần hai
    assert len(run_client.get("/api/reports/inbox").json()["reports"]) == 1
    [row] = run_client.get("/api/jobs").json()["jobs"]
    assert row["last_run"]["status"] == "sent"


def test_run_now_is_limited_to_owner_director_and_active_jobs(run_client, service):
    job = save(service).job
    other = login(run_client, "nhanvien-012")
    assert run_client.post(f"/api/jobs/{job.job_id}/run", headers=other).status_code == 404

    owner = login(run_client, "quanly-q1")
    assert run_client.post(f"/api/jobs/{job.job_id}/pause", headers=owner).status_code == 200
    assert run_client.post(f"/api/jobs/{job.job_id}/run", headers=owner).status_code == 409
    assert run_client.post("/api/jobs/job_khong_co/run", headers=owner).status_code == 404

    director = login(run_client, "giamdoc")
    assert run_client.post(f"/api/jobs/{job.job_id}/run", headers=director).status_code == 409  # đang tạm dừng
    assert run_client.post(f"/api/jobs/{job.job_id}/resume", headers=director).status_code == 200
    assert run_client.post(f"/api/jobs/{job.job_id}/run", headers=director).json()["status"] == "sent"


def test_inbox_only_returns_the_reports_of_the_logged_in_user(run_client, service):
    job = save(service).job
    run_client.post(f"/api/jobs/{job.job_id}/run", headers=login(run_client, "quanly-q1"))
    login(run_client, "giamdoc")
    assert run_client.get("/api/reports/inbox").json() == {"reports": []}  # báo cáo gửi cho emp_011, không phải emp_001


def test_run_now_needs_login_and_csrf(run_client, service):
    job = save(service).job
    assert run_client.post(f"/api/jobs/{job.job_id}/run").status_code in (401, 403)
    login(run_client, "quanly-q1")
    assert run_client.post(f"/api/jobs/{job.job_id}/run").status_code == 403  # thiếu CSRF
    assert run_client.get("/api/reports/inbox").status_code == 200


def test_jobs_page_has_run_now_and_inbox_without_innerhtml(run_client):
    page = run_client.get("/jobs").text
    assert "Chạy ngay" in page and "Báo cáo đã nhận" in page and "/api/reports/inbox" in page
    assert "innerHTML" not in page


def test_run_now_after_a_failed_delivery_sends_only_to_who_has_not_received(run_client, service, monkeypatch):
    """Lần gửi lỗi giữa chừng: bấm "Chạy ngay" lại thì gửi nốt người chưa nhận, người đã nhận không bị gửi trùng."""
    import sqlite3

    from opsagent.scheduler.inbox import ReportInbox

    proposal = service.request(MANAGER, "Mỗi sáng thứ Hai 8 giờ gửi tồn kho cho tôi và giám đốc")
    assert proposal.outcome == "needs_confirmation", proposal.message
    job = service.confirm(MANAGER, proposal.confirmation_id).job
    assert job.recipients == ["emp_011", "emp_001"]
    headers = login(run_client, "quanly-q1")

    real_add = ReportInbox.add
    broken = {"on": True}

    def flaky_add(self, user_id, text):
        if broken["on"] and user_id == "emp_001":
            raise sqlite3.OperationalError("disk I/O error")
        real_add(self, user_id, text)

    monkeypatch.setattr(ReportInbox, "add", flaky_add)
    first = run_client.post(f"/api/jobs/{job.job_id}/run", headers=headers).json()
    assert first["status"] == "failed"
    assert len(run_client.get("/api/reports/inbox").json()["reports"]) == 1  # emp_011 đã nhận

    broken["on"] = False
    second = run_client.post(f"/api/jobs/{job.job_id}/run", headers=headers).json()
    assert second["status"] == "sent"
    assert len(run_client.get("/api/reports/inbox").json()["reports"]) == 1  # emp_011 không bị gửi trùng
    login(run_client, "giamdoc")
    assert len(run_client.get("/api/reports/inbox").json()["reports"]) == 1  # emp_001 nhận nốt
