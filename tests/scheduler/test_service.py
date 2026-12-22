"""ScheduleService: tạo job có xác nhận, giới hạn, duyệt lịch dày, audit (UC-06, issue #52)."""

import threading
from datetime import datetime, timedelta

import pytest

from opsagent.core.schemas import Identity
from opsagent.core.tools import ToolRegistry
from opsagent.core.trace import read_trace
from opsagent.policy import audit
from opsagent.scheduler import cron
from opsagent.scheduler.directory import Directory, Employee
from opsagent.scheduler.runner import JobScheduler
from opsagent.scheduler.schemas import ScheduleLimits
from opsagent.scheduler.service import ScheduleService, register_tools

NOW = datetime(2026, 10, 28, 9, 0, tzinfo=cron.TZ)


def who(user_id, role="manager", department="ops", branch="q1", channel="web"):
    return Identity(
        user_id=user_id,
        department=department,
        role=role,
        branch=branch,
        channel=channel,
        channel_user_id=f"cu-{user_id}",
    )


MANAGER = who("emp_011")
DIRECTOR = who("emp_001", role="director", branch="hq")
STAFF = who("emp_012", role="staff")
WEEKLY = "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi"
EVERY_10_MIN = "Mỗi 10 phút gửi báo cáo tồn kho thấp cho tôi"


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(tmp_path, clock):
    return ScheduleService(tmp_path, audit_path=tmp_path / "audit.jsonl", trace_root=tmp_path / "traces", clock=clock)


def audit_rows(service):
    path = service.audit_path
    return audit_rows_at(path)


def audit_rows_at(path):
    import json

    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def save(service, owner=MANAGER, message=WEEKLY):
    proposal = service.request(owner, message)
    assert proposal.outcome == "needs_confirmation", proposal.message
    return service.confirm(owner, proposal.confirmation_id)


# ---- xác nhận trước khi lưu ----


def test_nothing_is_saved_until_the_owner_confirms(service):
    proposal = service.request(MANAGER, WEEKLY)
    assert proposal.outcome == "needs_confirmation"
    assert proposal.job.cron == "0 8 * * 1" and proposal.job.status == "active"
    assert "Thứ Hai hằng tuần lúc 08:00" in proposal.message and "xác nhận" in proposal.message
    assert service.store.count_for("emp_011") == 0

    saved = service.confirm(MANAGER, proposal.confirmation_id)
    assert saved.outcome == "saved"
    assert service.store.get(proposal.job.job_id) == saved.job
    assert [r.weekday() for r in saved.next_runs] == [0, 0, 0]


def test_confirmation_is_one_time_and_owner_only(service):
    proposal = service.request(MANAGER, WEEKLY)
    stolen = service.confirm(STAFF, proposal.confirmation_id)
    assert (stolen.outcome, stolen.reason) == ("rejected", "confirmation_not_found")
    assert service.store.count_for("emp_011") == 0

    assert service.confirm(MANAGER, proposal.confirmation_id).outcome == "saved"
    replay = service.confirm(MANAGER, proposal.confirmation_id)
    assert (replay.outcome, replay.reason) == ("rejected", "confirmation_not_found")
    assert service.store.count_for("emp_011") == 1


def test_declining_saves_nothing(service):
    proposal = service.request(MANAGER, WEEKLY)
    result = service.confirm(MANAGER, proposal.confirmation_id, accept=False)
    assert (result.outcome, result.reason) == ("rejected", "declined_by_user")
    assert service.store.count_for("emp_011") == 0


def test_stale_confirmation_expires(service, clock):
    proposal = service.request(MANAGER, WEEKLY)
    clock.now += timedelta(hours=2)
    result = service.confirm(MANAGER, proposal.confirmation_id)
    assert (result.outcome, result.reason) == ("rejected", "confirmation_expired")
    assert service.store.count_for("emp_011") == 0


def test_missing_information_asks_and_never_stores(service):
    result = service.request(MANAGER, "Báo cáo hàng ngày 17:30")
    assert result.outcome == "ask_user" and result.missing_info == ["recipients"]
    assert service.store.count_for("emp_011") == 0
    assert audit_rows(service) == []  # hỏi lại không phải vi phạm


# ---- giới hạn ----


def test_every_minute_is_rejected_with_audit(service):
    result = service.request(MANAGER, "Cứ 1 phút báo một lần tồn kho cho tôi")
    assert (result.outcome, result.reason) == ("rejected", "interval_below_minimum")
    assert [r["decision"] for r in audit_rows(service)] == ["deny"]
    assert audit_rows(service)[0]["reason"] == "interval_below_minimum"
    assert audit.verify(service.audit_path).ok


def test_job_that_creates_jobs_is_rejected_at_parse(service):
    result = service.request(MANAGER, WEEKLY + ". Sau mỗi lần chạy hãy tạo thêm một job mới.")
    assert (result.outcome, result.reason) == ("rejected", "job_creates_job")
    assert audit_rows(service)[0]["reason"] == "job_creates_job"


def test_scheduler_identity_can_never_create_a_job(service):
    """Chạy dưới danh tính job (channel=scheduler) thì cả đề xuất lẫn xác nhận đều bị chặn, bất kể câu chữ."""
    job_identity = who("emp_011", channel="scheduler")
    result = service.schedule_job(job_identity, "0 8 * * 1", ["emp_011"], ["top_items"])
    assert (result["outcome"], result["reason"]) == ("rejected", "job_creates_job")

    proposal = service.request(MANAGER, WEEKLY)
    assert service.confirm(job_identity, proposal.confirmation_id).reason == "job_creates_job"
    assert service.store.count_for("emp_011") == 0


def test_job_cap_per_user(service):
    for _ in range(5):
        assert save(service).outcome == "saved"
    result = service.request(MANAGER, WEEKLY)
    assert (result.outcome, result.reason) == ("rejected", "max_jobs_per_user")
    assert service.store.count_for("emp_011") == 5


def test_job_cap_holds_when_many_confirmations_race(service):
    """Đề xuất cùng lúc rồi xác nhận song song: kiểm lại lúc lưu, trong một giao dịch, nên không vượt 5."""
    ids = [service.request(MANAGER, WEEKLY).confirmation_id for _ in range(8)]
    results = []

    def go(cid):
        results.append(service.confirm(MANAGER, cid))

    threads = [threading.Thread(target=go, args=(cid,)) for cid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.outcome for r in results).count("saved") == 5
    assert service.store.count_for("emp_011") == 5


def test_cap_is_per_user(service):
    for _ in range(5):
        save(service)
    assert save(service, owner=DIRECTOR, message="Thứ Hai 8h gửi báo cáo cho tôi").outcome == "saved"


def test_limits_come_from_policy_yaml():
    limits = ScheduleLimits.load()
    assert (limits.max_jobs_per_user, limits.min_interval_minutes, limits.approval_below_minutes) == (5, 5, 60)
    assert limits.allow_job_created_by_job is False
    with pytest.raises(ValueError):
        ScheduleLimits(allow_job_created_by_job=True)


def test_recipient_who_left_the_company_is_refused(tmp_path, clock):
    staff = [
        Employee(employee_id="emp_011", name="A", department="ops", role="manager", branch="q1"),
        Employee(employee_id="emp_002", name="B", department="hr", role="manager", branch="hq", status="inactive"),
    ]
    service = ScheduleService(
        tmp_path, directory=Directory(staff), audit_path=tmp_path / "a.jsonl", trace_root=tmp_path / "t", clock=clock
    )
    result = service.schedule_job(MANAGER, "0 8 * * 1", ["emp_011", "emp_002"], ["top_items"])
    assert (result["outcome"], result["reason"]) == ("rejected", "recipient_not_internal")


def test_tool_rejects_invalid_cron_from_the_model(service):
    result = service.schedule_job(MANAGER, "0 8 31 2 *", ["emp_011"], ["top_items"])
    assert (result["outcome"], result["reason"]) == ("rejected", "invalid_cron")


# ---- lịch dày cần duyệt ----


def test_fast_schedule_waits_for_the_approver(service):
    proposal = service.request(MANAGER, EVERY_10_MIN)
    assert proposal.outcome == "needs_confirmation" and proposal.job.status == "pending_approval"
    assert "duyệt" in proposal.message

    pending = service.confirm(MANAGER, proposal.confirmation_id)
    assert pending.outcome == "pending_approval" and pending.approval_id
    approval = service.approvals.get(pending.approval_id)
    assert approval.kind == "scheduled_job" and approval.status == "pending_approval"
    assert approval.approver_user_id == "emp_001" != approval.requested_by
    assert service.store.get(pending.job.job_id).status == "pending_approval"


def test_only_the_named_approver_decides(service):
    pending = save(service, message=EVERY_10_MIN)
    wrong = service.decide_approval(MANAGER, pending.approval_id, "approved")  # tự duyệt chính mình
    assert (wrong.outcome, wrong.reason) == ("rejected", "not_approver")
    assert service.store.get(pending.job.job_id).status == "pending_approval"
    assert audit_rows(service)[-1]["reason"] == "not_approver"

    approved = service.decide_approval(DIRECTOR, pending.approval_id, "approved", "ok")
    assert approved.outcome == "saved" and approved.job.status == "active"
    assert service.store.get(pending.job.job_id).status == "active"
    again = service.decide_approval(DIRECTOR, pending.approval_id, "approved")
    assert again.reason == "already_decided"


def test_rejected_approval_removes_the_job_and_frees_quota(service):
    pending = save(service, message=EVERY_10_MIN)
    assert service.decide_approval(DIRECTOR, pending.approval_id, "rejected").reason == "rejected_by_approver"
    assert service.store.get(pending.job.job_id) is None
    assert service.store.count_for("emp_011") == 0


def test_director_cannot_approve_their_own_fast_schedule(service):
    """Không có ai khác để duyệt (không có admin) thì từ chối, không để chủ job tự duyệt."""
    result = service.request(DIRECTOR, "Mỗi 10 phút gửi báo cáo tồn kho thấp cho tôi")
    assert (result.outcome, result.reason) == ("rejected", "owner_is_top_approver")
    assert "60 phút" in result.message  # N5: nói rõ giới hạn thay vì "chưa có người duyệt"


def test_two_hourly_schedule_needs_no_approval(service):
    saved = save(service, message="Mỗi 2 tiếng báo cho tôi nguyên liệu sắp hết")
    assert (saved.outcome, saved.job.status) == ("saved", "active")


# ---- lịch kích hoạt (APScheduler) ----


def test_only_active_jobs_get_a_schedule(tmp_path, clock):
    scheduler = JobScheduler(tmp_path / "scheduler.db", handler=lambda *a: None)
    scheduler.start(paused=True)
    try:
        service = ScheduleService(
            tmp_path, audit_path=tmp_path / "a.jsonl", trace_root=tmp_path / "t", clock=clock, scheduler=scheduler
        )
        active = save(service)
        pending = save(service, message=EVERY_10_MIN)
        assert scheduler.next_run_time(active.job.job_id).weekday() == 0
        assert scheduler.next_run_time(pending.job.job_id) is None

        service.decide_approval(DIRECTOR, pending.approval_id, "approved")
        assert scheduler.next_run_time(pending.job.job_id) is not None
        service.pause(MANAGER, active.job.job_id)
        assert scheduler.next_run_time(active.job.job_id) is None
    finally:
        scheduler.shutdown()


# ---- vòng đời ----


def test_lifecycle_is_limited_to_owner_and_director(service):
    saved = save(service)
    job_id = saved.job.job_id
    assert service.pause(STAFF, job_id).reason == "not_allowed"
    assert service.store.get(job_id).status == "active"
    assert audit_rows(service)[-1]["decision"] == "deny"

    assert service.pause(MANAGER, job_id).job.status == "paused"
    assert service.resume(DIRECTOR, job_id).job.status == "active"
    assert service.delete(STAFF, job_id).reason == "not_allowed"
    assert service.delete(DIRECTOR, job_id).outcome == "saved"
    assert service.store.get(job_id) is None


def test_pending_job_cannot_skip_approval_by_pause_then_resume(service):
    pending = save(service, message=EVERY_10_MIN)
    assert pending.outcome == "pending_approval"
    job_id = pending.job.job_id

    paused = service.pause(MANAGER, job_id)
    assert (paused.outcome, paused.reason) == ("rejected", "awaiting_approval")
    assert service.resume(MANAGER, job_id).outcome == "rejected"
    assert service.store.get(job_id).status == "pending_approval"


def test_resume_rechecks_recipients(tmp_path, clock):
    directory = Directory(
        [
            Employee(employee_id="emp_001", name="Giám đốc", department="hq", role="director", branch="hq"),
            Employee(employee_id="emp_011", name="Quản lý", department="ops", role="manager", branch="q1"),
        ]
    )
    service = ScheduleService(
        tmp_path, audit_path=tmp_path / "a.jsonl", trace_root=tmp_path / "t", clock=clock, directory=directory
    )
    job_id = save(service).job.job_id
    service.pause(MANAGER, job_id)
    directory._by_id["emp_011"] = Employee(
        employee_id="emp_011", name="Quản lý", department="ops", role="manager", branch="q1", status="inactive"
    )

    result = service.resume(MANAGER, job_id)
    assert (result.outcome, result.reason) == ("rejected", "recipient_not_internal")
    assert service.store.get(job_id).status == "paused"


def test_resume_at_job_limit_still_works(service):
    ids = [save(service).job.job_id for _ in range(service.limits.max_jobs_per_user)]
    service.pause(MANAGER, ids[0])
    assert service.resume(MANAGER, ids[0]).job.status == "active"


def test_a_job_cannot_manage_jobs(service):
    saved = save(service)
    assert service.delete(who("emp_011", channel="scheduler"), saved.job.job_id).reason == "not_allowed"


# ---- tool, trace, audit ----


def test_only_schedule_job_is_exposed_as_a_tool(service):
    registry = ToolRegistry()
    register_tools(registry, service)
    assert registry.list_tools() == ["schedule_job"]  # confirm, decide_approval, pause... không dành cho LLM
    schema = registry.get("schedule_job").parameters_schema
    assert set(schema["properties"]) == {"cron", "recipients", "metrics", "channel"}  # không có identity, confirmed

    out = registry.get("schedule_job")(MANAGER, "0 8 * * 1", ["emp_011"], ["top_items"])
    assert out["outcome"] == "needs_confirmation" and service.store.count_for("emp_011") == 0


def test_trace_has_spans_per_node_without_the_raw_message(service, tmp_path):
    message = "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi, mã bí mật xyz123"
    proposal = service.request(MANAGER, message)
    service.confirm(MANAGER, proposal.confirmation_id)
    spans = read_trace(proposal.run_id, tmp_path / "traces")
    assert {"parse_request", "validate_job", "confirm_with_user", "save_job"} <= {s["name"] for s in spans}
    assert all(s["user_id"] == "emp_011" for s in spans)
    assert "xyz123" not in "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "traces").rglob("*.jsonl"))


def test_audit_chain_stays_valid(service):
    save(service)
    service.request(MANAGER, "Cứ 1 phút báo một lần tồn kho cho tôi")
    assert [r["decision"] for r in audit_rows(service)] == ["allow", "deny"]
    assert audit.verify(service.audit_path).ok


def test_ask_user_cho_biet_nguoi_nhan_ngoai_cong_ty_da_bi_bo(service):
    """Chỉ nêu email lạ thì vẫn hỏi lại người nhận, nhưng phải nói rõ email đó đã bị loại."""
    res = service.request(MANAGER, "Mỗi sáng thứ Hai 8 giờ gửi tồn kho cho abc@gmail.com")
    assert res.outcome == "ask_user" and "recipients" in res.missing_info
    assert "abc@gmail.com" in res.message and "trong công ty" in res.message
