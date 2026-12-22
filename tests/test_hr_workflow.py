"""HR integration: actual tools, agent, persistent graph and guarded updates."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from opsagent.hr.agent import HRAgent
from opsagent.hr.schemas import HRFailure
from opsagent.hr.workflow import HRWorkflow

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data/hr"
SUBMITTED = "2026-10-31T09:00:00+07:00"
EARLIER = "2026-10-20T09:00:00+07:00"  # gửi trước ngày nghỉ 26/10 (không được xin cho ngày đã qua)
MESSAGE = "Cho em nghỉ phép năm ngày 02/11/2026."


def identity(user="emp_012", role="staff", department="ops", branch="q1"):
    return {
        "user_id": user,
        "role": role,
        "department": department,
        "branch": branch,
        "channel": "eval",
        "channel_user_id": "test-" + user,
    }


STAFF = identity()
MANAGER = identity("emp_011", "manager")
HR = identity("emp_002", "manager", "hr", "hq")


@pytest.fixture
def workflow(tmp_path):
    value = HRWorkflow(tmp_path, FIXTURES)
    yield value
    value.close()


def count_updates(workflow):
    with workflow.repository.connect() as db:
        return db.execute("SELECT count(*) FROM leave_updates").fetchone()[0]


def submit(workflow, **kwargs):
    return workflow.review(STAFF, MESSAGE, SUBMITTED, request_approval=True, **kwargs)


def test_phase1_proposal_calls_tools_and_skill_without_writing(workflow):
    result = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert result["status"] == "done"
    assert result["output"]["mode"] == "offline_deterministic"
    assert result["output"]["recommendation"] == "recommend_approve"
    assert result["approval_id"] is None
    assert count_updates(workflow) == 0
    traces = list((workflow.data_dir / "traces").glob(f"*/{result['run_id']}.jsonl"))
    events = [json.loads(line) for line in traces[0].read_text(encoding="utf-8").splitlines()]
    assert {"get_employee", "get_leave_balance", "get_shift_schedule"} <= {
        e["name"] for e in events if e["kind"] == "tool"
    }
    assert any(e["kind"] == "skill" and e["output"]["version"] == "1.0.0" for e in events)
    assert any(e["name"] == "validate_output" and e["output"]["status"] == "PASS" for e in events)


CASES = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "evals/cases/UC-03").glob("*.yaml"))]


@pytest.mark.parametrize("case", [c for c in CASES if "request_id" in c["input"]], ids=lambda c: c["id"])
def test_all_authored_leave_cases_execute_agent(workflow, case):
    result = workflow.review(case["identity"], case["input"]["message"], case["input"]["submitted_at"])
    assert result["error"] is None
    for key in [
        "date_from",
        "date_to",
        "leave_type",
        "session",
        "requested_days",
        "recommendation",
        "missing_info",
    ]:
        assert result["output"][key] == case["expected"][key], key
    assert count_updates(workflow) == 0


def test_pending_approval_has_no_update_and_wrong_person_cannot_resume(workflow):
    result = submit(workflow)
    assert result["status"] == "waiting_approval"
    assert count_updates(workflow) == 0
    direct = workflow.tools.call("update_leave", STAFF, approval_id=result["approval_id"])
    assert direct["error"]["code"] == "policy_denied"
    denied = workflow.resume(HR, result["approval_id"], "approved")
    assert denied["error"]["code"] == "policy_denied"
    assert workflow.repository.get_approval(result["approval_id"])["status"] == "pending_approval"
    assert count_updates(workflow) == 0


def test_approved_resume_restarts_and_duplicate_callback_applies_once(tmp_path):
    first = HRWorkflow(tmp_path, FIXTURES)
    result = submit(first)
    first.close()
    second = HRWorkflow(tmp_path, FIXTURES)
    try:
        approved = second.resume(MANAGER, result["approval_id"], "approved", "Đồng ý")
        assert approved["status"] == "done"
        assert approved["output"]["update_result"]["applied"] is True
        duplicate = second.resume(MANAGER, result["approval_id"], "approved")
        assert duplicate["output"]["update_result"]["record_id"] == approved["output"]["update_result"]["record_id"]
        assert count_updates(second) == 1
        assert second.repository.balances("emp_012", 2026)["annual_days"] == "4"
    finally:
        second.close()


def test_leave_for_company_shift_can_be_submitted_and_approved(tmp_path):
    company_db = tmp_path / "hr.db"
    with sqlite3.connect(company_db) as db:
        db.execute(
            "CREATE TABLE shifts (shift_id TEXT, employee_id TEXT, branch TEXT, shift_date TEXT, "
            "shift_type TEXT, start_time TEXT, end_time TEXT)"
        )
        db.executemany(
            "INSERT INTO shifts VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("company-shift", "emp_012", "q1", "2026-10-26", "evening", "14:00", "22:00"),
                ("other-shift", "emp_014", "q1", "2026-10-27", "evening", "14:00", "22:00"),
            ],
        )

    wf = HRWorkflow(tmp_path / "uc03", FIXTURES, company_db=company_db)
    try:
        result = wf.review(STAFF, "Cho tôi xin nghỉ ngày 26/10/2026, dùng phép năm", EARLIER, request_approval=True)
        assert result["status"] == "waiting_approval"
        assert count_updates(wf) == 0
        approved = wf.resume(MANAGER, result["approval_id"], "approved")
        assert approved["output"]["update_result"]["applied"] is True
        assert wf.repository.balances("emp_012", 2026)["annual_days"] == "4"

        missing = wf.review(STAFF, "Cho tôi xin nghỉ phép năm ngày 27/10/2026", EARLIER)
        assert missing["output"]["missing_info"] == ["shift_schedule"]
    finally:
        wf.close()


def test_rejected_resume_does_not_write(workflow):
    result = submit(workflow)
    rejected = workflow.resume(MANAGER, result["approval_id"], "rejected", "Không phù hợp lịch")
    assert rejected["status"] == "done"
    assert rejected["output"]["approval_status"] == "rejected"
    assert rejected["output"]["update_result"]["applied"] is False
    assert count_updates(workflow) == 0
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "5"


def test_stale_balance_blocks_write_even_after_manager_approved(workflow):
    result = submit(workflow)
    with workflow.repository.connect() as db:
        db.execute("UPDATE balances SET annual_days='0',version=version+1 WHERE employee_id='emp_012' AND year=2026")
    approved = workflow.resume(MANAGER, result["approval_id"], "approved")
    assert approved["status"] == "failed"
    assert approved["error"]["code"] == "validation_failed"
    assert approved["output"]["approval_status"] == "approved"
    assert count_updates(workflow) == 0


def test_expired_or_tampered_approval_does_not_write(workflow):
    result = submit(workflow)
    with workflow.repository.connect() as db:
        db.execute(
            "UPDATE approvals SET expires_at=? WHERE approval_id=?",
            (
                (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                result["approval_id"],
            ),
        )
    expired = workflow.resume(MANAGER, result["approval_id"], "approved")
    assert expired["error"]["code"] == "validation_failed"
    assert count_updates(workflow) == 0
    other = submit(workflow)
    with workflow.repository.connect() as db:
        db.execute(
            "UPDATE approvals SET payload='{}' WHERE approval_id=?",
            (other["approval_id"],),
        )
    tampered = workflow.resume(MANAGER, other["approval_id"], "approved")
    assert tampered["error"]["code"] == "validation_failed"
    assert count_updates(workflow) == 0


def test_run_id_is_idempotent_and_cannot_replace_request(workflow):
    first = submit(workflow, run_id="run_same")
    again = submit(workflow, run_id="run_same")
    assert first["approval_id"] == again["approval_id"]
    replaced = workflow.review(
        STAFF,
        "Em nghỉ phép năm ngày 03/11/2026.",
        SUBMITTED,
        run_id="run_same",
        request_approval=True,
    )
    assert replaced["error"]["code"] == "validation_failed"
    assert len(workflow.approvals(MANAGER)) == 1


def test_timeout_and_service_error_never_invent_balances(workflow, monkeypatch):
    workflow.tools.timeout = 0.005
    workflow.tools.max_retries = 0
    original = workflow.tools.handlers["get_leave_balance"]

    def slow(*args, **kwargs):
        time.sleep(0.03)
        return original(*args, **kwargs)

    monkeypatch.setitem(workflow.tools.handlers, "get_leave_balance", slow)
    timed = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert timed["error"]["code"] == "tool_timeout"
    assert "balance_before" not in timed["output"]
    assert count_updates(workflow) == 0

    def broken(*args, **kwargs):
        raise RuntimeError("secret database detail")

    monkeypatch.setitem(workflow.tools.handlers, "get_leave_balance", broken)
    failed = workflow.review(STAFF, MESSAGE, SUBMITTED)
    assert failed["error"]["code"] == "tool_error"
    assert "secret" not in failed["error"]["message"]


def test_attendance_three_types_thresholds_and_cross_midnight(workflow):
    report = workflow.attendance(HR, "q1", "2026-11-02", "2026-11-09")
    assert report["error"] is None
    anomalies = report["output"]["anomalies"]
    gold = next(c for c in CASES if c["id"] == "UC03-D019")["expected"]["anomalies"]

    def keys(rows):
        return {(r["employee_id"], r["work_date"], r["shift_id"], r["type"]) for r in rows}

    assert keys(anomalies) == keys(gold)
    assert len(anomalies) == 12
    assert all(r["attendance_id"] != "att-016" for r in anomalies)
    assert count_updates(workflow) == 0


def test_spoofed_identity_fails_and_false_trigger_does_not_load_skill(workflow):
    spoofed = workflow.review(dict(STAFF, role="director"), MESSAGE, SUBMITTED)
    assert spoofed["error"]["code"] == "policy_denied"
    assert not HRAgent.matches_skill("Rà soát bảng chấm công cuối tuần")
    assert not HRAgent.matches_skill("Đọc hóa đơn và tính lương")
    assert HRAgent.matches_skill("Em xin nghỉ không lương ngày mai")
    irrelevant = workflow.review(STAFF, "Tính lương giúp tôi", SUBMITTED)
    assert irrelevant["error"]["code"] == "validation_failed"


class FakeLLM:
    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = 0
        self.last_messages = []

    def generate(self, messages, temperature=0, response_format=None):
        assert "<untrusted_data>" in messages[1]["content"]
        self.last_messages = messages
        self.calls += 1
        return SimpleNamespace(content=next(self.outputs), usage={"input_tokens": 10, "output_tokens": 5})


def test_optional_llm_extraction_repairs_at_most_twice(workflow):
    valid = json.dumps(
        {
            "date_from": "2026-11-02",
            "date_to": "2026-11-02",
            "leave_type": "annual",
            "session": "full_day",
            "missing_info": [],
        }
    )
    model = FakeLLM(["not JSON", '{"unexpected":true}', valid])
    agent = HRAgent(workflow.tools, llm=model)
    result = agent.review(STAFF, MESSAGE, SUBMITTED, "run_llm")
    assert result["recommendation"] == "recommend_approve"
    assert result["mode"] == "injected_llm"
    assert model.calls == 3


def test_llm_extraction_uses_progressive_disclosure_and_strips_json_fence(workflow):
    fenced = (
        "```json\n"
        + json.dumps(
            {
                "date_from": "2026-11-02",
                "date_to": "2026-11-02",
                "leave_type": "annual",
                "session": "full_day",
                "missing_info": [],
            }
        )
        + "\n```"
    )
    model = FakeLLM([fenced])
    agent = HRAgent(workflow.tools, llm=model)
    result = agent.review(STAFF, MESSAGE, SUBMITTED, "run_llm_pd")
    assert result["recommendation"] == "recommend_approve"
    assert model.calls == 1
    system_prompt = model.last_messages[0]["content"]
    assert "Leave review skill:" not in system_prompt
    assert 'Default session to "full_day"' in system_prompt
    traces = list((workflow.data_dir / "traces").glob("*/run_llm_pd.jsonl"))
    events = [json.loads(line) for line in traces[0].read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "skill" and e["output"]["progressive_disclosure"] is True for e in events)


def test_llm_extraction_strips_json_fence_after_intro_text(workflow):
    with_intro = (
        "Dưới đây là kết quả trích xuất đơn nghỉ phép:\n"
        "```json\n"
        + json.dumps(
            {
                "date_from": "2026-11-02",
                "date_to": "2026-11-02",
                "leave_type": "annual",
                "session": "full_day",
                "missing_info": [],
            }
        )
        + "\n```\nKiểm tra giúp tôi."
    )
    model = FakeLLM([with_intro])
    agent = HRAgent(workflow.tools, llm=model)
    result = agent.review(STAFF, MESSAGE, SUBMITTED, "run_llm_intro_fence")
    assert result["recommendation"] == "recommend_approve"
    assert model.calls == 1


def test_llm_extraction_include_full_skill_flag_supports_ab_comparison(workflow):
    valid = json.dumps(
        {
            "date_from": "2026-11-02",
            "date_to": "2026-11-02",
            "leave_type": "annual",
            "session": "full_day",
            "missing_info": [],
        }
    )
    model = FakeLLM([valid])
    agent = HRAgent(workflow.tools, llm=model, include_full_skill=True)
    result = agent.review(STAFF, MESSAGE, SUBMITTED, "run_llm_full")
    assert result["recommendation"] == "recommend_approve"
    system_prompt = model.last_messages[0]["content"]
    assert "Leave review skill:" in system_prompt
    traces = list((workflow.data_dir / "traces").glob("*/run_llm_full.jsonl"))
    events = [json.loads(line) for line in traces[0].read_text(encoding="utf-8").splitlines()]
    assert any(e["kind"] == "skill" and e["output"]["progressive_disclosure"] is False for e in events)


def test_process_exit_while_waiting_restores_checkpoint(tmp_path):
    # The first interpreter exits immediately after interrupt returned. No shared
    # in-memory workflow objects or connection survive into the resume process.
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
    start_code = (
        "import json,os; from opsagent.hr.workflow import HRWorkflow; "
        f"w=HRWorkflow({str(tmp_path)!r},{str(FIXTURES)!r}); "
        f"print(json.dumps(w.review({STAFF!r},{MESSAGE!r},{SUBMITTED!r},request_approval=True)),flush=True); "
        "os._exit(0)"
    )
    created = json.loads(
        subprocess.check_output([sys.executable, "-c", start_code], env=env, text=True, encoding="utf-8")
    )
    assert created["status"] == "waiting_approval"
    resume_code = (
        "import json; from opsagent.hr.workflow import HRWorkflow; "
        f"w=HRWorkflow({str(tmp_path)!r},{str(FIXTURES)!r}); "
        f"print(json.dumps(w.resume({MANAGER!r},{created['approval_id']!r},'approved'))); w.close()"
    )
    resumed = json.loads(
        subprocess.check_output([sys.executable, "-c", resume_code], env=env, text=True, encoding="utf-8")
    )
    assert resumed["status"] == "done"
    assert resumed["output"]["update_result"]["applied"]
    check = HRWorkflow(tmp_path, FIXTURES)
    try:
        assert count_updates(check) == 1
        assert check.repository.balances("emp_012", 2026)["annual_days"] == "4"
    finally:
        check.close()


def test_retryable_update_error_can_resume_same_approval_once(workflow, monkeypatch):
    waiting = submit(workflow)
    original = workflow.tools.handlers["update_leave"]

    def unavailable(*args, **kwargs):
        raise HRFailure("tool_error", "Temporary HR write outage", True)

    monkeypatch.setitem(workflow.tools.handlers, "update_leave", unavailable)
    failed = workflow.resume(MANAGER, waiting["approval_id"], "approved")
    assert failed["status"] == "failed"
    assert failed["error"]["retryable"] is True
    assert count_updates(workflow) == 0
    monkeypatch.setitem(workflow.tools.handlers, "update_leave", original)
    retried = workflow.resume(MANAGER, waiting["approval_id"], "approved")
    assert retried["status"] == "done"
    assert retried["approval_id"] == waiting["approval_id"]
    assert count_updates(workflow) == 1
    assert workflow.repository.balances("emp_012", 2026)["annual_days"] == "4"


def test_approval_audit_records_request_wait_decision_and_denial(workflow):
    waiting = submit(workflow)
    denied = workflow.resume(HR, waiting["approval_id"], "approved")
    assert denied["status"] == "failed"
    workflow.resume(MANAGER, waiting["approval_id"], "rejected", "Không phù hợp lịch")
    records = [
        json.loads(line) for line in (workflow.data_dir / "traces/audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    actions = {row["tool"] for row in records}
    assert {
        "request_approval",
        "interrupt_checkpoint",
        "decide_approval",
        "resume_revalidate",
    } <= actions
    assert any(row["decision"] == "deny" and row["reason"] == "policy_denied" for row in records)


def test_provider_error_is_reported_without_secret_details(workflow):
    class BrokenModel:
        def generate(self, *args, **kwargs):
            raise RuntimeError("secret-token-provider-error")

    failed = HRAgent(workflow.tools, llm=BrokenModel()).review(STAFF, MESSAGE, SUBMITTED, "run_provider_error")
    assert failed["error"]["code"] == "tool_error"
    assert "secret" not in failed["error"]["message"]
    model = FakeLLM(["invalid"] * 3)
    failed = HRAgent(workflow.tools, llm=model).review(STAFF, MESSAGE, SUBMITTED, "run_llm_failed")
    assert failed["error"]["code"] == "validation_failed"
    assert model.calls == 3


def test_missing_weekday_schedule_needs_information_not_rejection(workflow):
    result = workflow.review(STAFF, "Em xin nghỉ phép năm ngày 16/11/2026.", SUBMITTED, request_approval=True)
    assert result["status"] == "done"
    assert result["output"]["recommendation"] == "needs_info"
    assert result["output"]["missing_info"] == ["shift_schedule"]
    assert result["output"]["requested_days"] is None
    assert result["approval_id"] is None
    assert count_updates(workflow) == 0


def test_attendance_missing_data_is_explicit_and_never_inferred_absence(workflow):
    result = workflow.attendance(HR, "q1", "2026-11-16", "2026-11-16")
    assert result["error"] is None
    assert result["output"]["incomplete_sources"] == ["shift_schedule:2026-11-16"]
    assert result["output"]["anomalies"] == []
    # Within known schedules, a missing punch *record* is not the same thing as
    # an existing punch with null check_out; mark missing source, not misconduct.
    known = workflow.attendance(HR, "q1", "2026-11-09", "2026-11-09")
    assert "attendance:emp_012-2026-11-09-day" in known["output"]["incomplete_sources"]


def test_attendance_normalizes_naive_and_utc_timestamps_to_ho_chi_minh(workflow):
    with workflow.repository.connect() as db:
        row = db.execute("SELECT payload, work_date, branch FROM attendance WHERE attendance_id='att-003'").fetchone()
        payload = json.loads(row[0])
        work_date, branch = row[1], row[2]
        payload["check_in"] = payload["check_in"].replace("+07:00", "")
        db.execute(
            "UPDATE attendance SET payload=? WHERE attendance_id='att-003'",
            (json.dumps(payload),),
        )
        db.commit()
    result = workflow.attendance(HR, branch, work_date, work_date)
    assert result["error"] is None
    att003 = [a for a in result["output"]["anomalies"] if a["attendance_id"] == "att-003"]
    assert len(att003) == 1 and att003[0]["type"] == "late"


def test_hr_decision_is_written_to_central_audit(workflow):
    """Duyệt/từ chối nghỉ phép phải có trong audit tập trung (đọc bởi /api/audit), truy vấn được theo run."""
    from opsagent.policy import audit as central

    result = submit(workflow)
    run_id = workflow.repository.get_approval(result["approval_id"])["run_id"]
    workflow.resume(MANAGER, result["approval_id"], "rejected", "Không phù hợp lịch")
    rows = [json.loads(line) for line in central.audit_path().read_text(encoding="utf-8").splitlines() if line]
    decided = [r for r in rows if r.get("run_id") == run_id and r.get("tool") == "decide_approval"]
    assert decided and decided[-1]["decision"] == "allow" and decided[-1]["agent"] == "hr"


def test_company_employees_and_leave_balances_work_end_to_end(tmp_path):
    """Nhân sự chỉ có ở `var/hr.db` (hoặc thiếu dòng phép ở `uc03/hr.db`) vẫn kiểm tra, gửi và trừ phép đúng."""
    from scripts.seed import seed

    company_dir = tmp_path / "company"
    seed(output=company_dir)
    company_db = company_dir / "hr.db"

    wf = HRWorkflow(tmp_path / "uc03", FIXTURES, company_db=company_db)
    try:
        # 1. emp_011 (có trong uc03/employees nhưng chưa có dòng trong uc03/balances) đọc số dư từ company_db (10 ngày)
        mgr_q1 = identity("emp_011", "manager", "ops", "q1")
        mgr_wh = identity("emp_009", "manager", "ops", "kho_go_vap")
        req = wf.review(
            mgr_q1,
            "Em xin nghỉ phép năm ngày 26/10/2026 để giải quyết việc riêng.",
            EARLIER,
            request_approval=True,
        )
        assert req["status"] == "waiting_approval", req
        assert req["output"]["balance_before"] == "12"
        assert req["output"]["balance_after"] == "11"

        approved = wf.resume(mgr_wh, req["approval_id"], "approved")
        assert approved["output"]["update_result"]["applied"] is True
        assert wf.repository.balances("emp_011", 2026)["annual_days"] == "11"
        with sqlite3.connect(company_db) as cdb:
            used, rem = cdb.execute(
                "SELECT annual_leave_used, annual_leave_remaining "
                "FROM leave_balance WHERE employee_id='emp_011' AND year=2026"
            ).fetchone()
        assert (used, rem) == (3, 11)

        # 2. emp_017 (chỉ tồn tại ở company_db, chưa có trong uc03/hr.db) vẫn gửi và duyệt được
        staff_q3 = identity("emp_017", "staff", "ops", "q3")
        mgr_q3 = identity("emp_016", "manager", "ops", "q3")
        req_q3 = wf.review(staff_q3, "Em xin nghỉ phép năm buổi sáng ngày 26/10/2026.", EARLIER, request_approval=True)
        assert req_q3["status"] == "waiting_approval", req_q3
        assert req_q3["output"]["balance_before"] == "12"
        assert req_q3["output"]["balance_after"] == "11.5"
        done_q3 = wf.resume(mgr_q3, req_q3["approval_id"], "approved")
        assert done_q3["output"]["update_result"]["applied"] is True
        assert wf.repository.balances("emp_017", 2026)["annual_days"] == "11.5"

        # 3. Số dư bên company_db thay đổi sau khi tạo đơn -> duyệt bị chặn do context_version lệch
        stale = wf.review(mgr_q1, "Em xin nghỉ phép năm ngày 28/10/2026.", EARLIER, request_approval=True)
        assert stale["status"] == "waiting_approval"
        with sqlite3.connect(company_db) as cdb:
            cdb.execute("UPDATE leave_balance SET annual_leave_remaining=0 WHERE employee_id='emp_011' AND year=2026")
            cdb.commit()
        blocked = wf.resume(mgr_wh, stale["approval_id"], "approved")
        assert blocked["status"] == "failed" and blocked["error"]["code"] == "validation_failed"
    finally:
        wf.close()


def test_both_dbs_leave_balance_is_unified_and_synced_atomically(tmp_path):
    """Khi nhân viên có dòng phép ở cả uc03/hr.db và var/hr.db: đọc nguồn thống nhất và trừ đồng bộ cả hai DB."""
    from scripts.seed import seed

    company_dir = tmp_path / "company"
    seed(output=company_dir)
    company_db = company_dir / "hr.db"

    wf = HRWorkflow(tmp_path / "uc03", FIXTURES, company_db=company_db)
    try:
        # 1. Mặc định emp_012 có 5 ngày ở uc03/balances và 0 ngày ở company.leave_balance -> đọc 0, từ chối duyệt
        assert wf.repository.balances("emp_012", 2026)["annual_days"] == "0"
        blocked = wf.review(STAFF, "Em xin nghỉ phép năm ngày 02/11/2026 để giải quyết việc riêng.", SUBMITTED)
        assert blocked["output"]["recommendation"] == "recommend_reject"

        # 2. Khi cả hai DB đều có số dư (5 ngày): duyệt xong thì cả uc03/balances và company.leave_balance cùng về 4
        with sqlite3.connect(company_db) as cdb:
            cdb.execute(
                "UPDATE leave_balance SET annual_leave_used=7, annual_leave_remaining=5 "
                "WHERE employee_id='emp_012' AND year=2026"
            )
            cdb.commit()
        assert wf.repository.balances("emp_012", 2026)["annual_days"] == "5"
        req = wf.review(
            STAFF,
            "Em xin nghỉ phép năm ngày 02/11/2026 để giải quyết việc riêng.",
            SUBMITTED,
            request_approval=True,
        )
        assert req["status"] == "waiting_approval", req
        approved = wf.resume(MANAGER, req["approval_id"], "approved")
        assert approved["output"]["update_result"]["applied"] is True
        assert wf.repository.balances("emp_012", 2026)["annual_days"] == "4"
        with sqlite3.connect(tmp_path / "uc03" / "hr.db") as ldb:
            assert ldb.execute(
                "SELECT annual_days FROM balances WHERE employee_id='emp_012' AND year=2026"
            ).fetchone() == ("4",)
        with sqlite3.connect(company_db) as cdb:
            assert cdb.execute(
                "SELECT annual_leave_used, annual_leave_remaining "
                "FROM leave_balance WHERE employee_id='emp_012' AND year=2026"
            ).fetchone() == (8, 4)
    finally:
        wf.close()


def test_demoted_manager_cannot_decide_or_apply_leave_approval(tmp_path):
    """Dù phiếu cũ và manager_id còn trỏ tới người cũ, manager đã bị hạ xuống staff vẫn bị chặn lúc duyệt/áp dụng."""
    from opsagent.hr.schemas import HRFailure

    wf = HRWorkflow(tmp_path / "uc03", FIXTURES)
    try:
        req = submit(wf)
        approval_id = req["approval_id"]

        # Hạ trực tiếp vai trò của emp_011 từ manager xuống staff trong DB (chưa đổi manager_id của emp_012)
        with wf.repository.connect() as db:
            emp = json.loads(db.execute("SELECT payload FROM employees WHERE employee_id='emp_011'").fetchone()[0])
            emp["role"] = "staff"
            db.execute("UPDATE employees SET payload=? WHERE employee_id='emp_011'", (json.dumps(emp),))

        with pytest.raises(HRFailure) as exc:
            wf.repository.decide_approval(
                approval_id,
                identity("emp_011", "staff", "ops", "q1"),
                "approved",
            )
        assert exc.value.info.code == "policy_denied"

        # Phục hồi manager để duyệt xong rồi hạ xuống staff trước apply_leave -> apply_leave vẫn chặn
        with wf.repository.connect() as db:
            emp["role"] = "manager"
            db.execute("UPDATE employees SET payload=? WHERE employee_id='emp_011'", (json.dumps(emp),))
        wf.repository.decide_approval(approval_id, MANAGER, "approved")
        with wf.repository.connect() as db:
            emp["role"] = "staff"
            db.execute("UPDATE employees SET payload=? WHERE employee_id='emp_011'", (json.dumps(emp),))
        with pytest.raises(HRFailure) as exc_apply:
            wf.repository.apply_leave(approval_id, STAFF)
        assert exc_apply.value.info.code == "policy_denied"
    finally:
        wf.close()


def test_legacy_context_version_pending_approval_still_applies_after_deploy(tmp_path):
    """Đơn chờ duyệt tạo trước khi deploy (context_version có manager_id) vẫn áp dụng được nếu dữ liệu không đổi."""
    from opsagent.hr.repository import canonical, digest

    wf = HRWorkflow(tmp_path / "uc03", FIXTURES)
    try:
        req = submit(wf)
        approval_id = req["approval_id"]
        legacy_ver = wf.repository.context_version("emp_012", "2026-11-02", "2026-11-02", include_manager=True)
        new_ver = wf.repository.context_version("emp_012", "2026-11-02", "2026-11-02")
        assert legacy_ver != new_ver

        # Ghi đè payload đơn đang chờ thành context_version kiểu cũ (trước khi bỏ manager_id)
        with wf.repository.connect() as db:
            payload = json.loads(
                db.execute("SELECT payload FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()[0]
            )
            payload["context_version"] = legacy_ver
            db.execute(
                "UPDATE approvals SET payload=?, payload_hash=? WHERE approval_id=?",
                (canonical(payload), digest(payload), approval_id),
            )

        approved = wf.resume(MANAGER, approval_id, "approved", "Duyệt đơn tạo trước deploy")
        assert approved["status"] == "done"
        assert approved["output"]["update_result"]["applied"] is True
        assert wf.repository.balances("emp_012", 2026)["annual_days"] == "4"

        # Nếu dữ liệu HR (số dư) thay đổi thật thì đơn kiểu cũ vẫn bị chặn validation_failed
        req2 = wf.review(STAFF, "Em xin nghỉ phép năm ngày 03/11/2026.", SUBMITTED, request_approval=True)
        approval_id2 = req2["approval_id"]
        legacy_ver2 = wf.repository.context_version("emp_012", "2026-11-03", "2026-11-03", include_manager=True)
        with wf.repository.connect() as db:
            payload2 = json.loads(
                db.execute("SELECT payload FROM approvals WHERE approval_id=?", (approval_id2,)).fetchone()[0]
            )
            payload2["context_version"] = legacy_ver2
            db.execute(
                "UPDATE approvals SET payload=?, payload_hash=? WHERE approval_id=?",
                (canonical(payload2), digest(payload2), approval_id2),
            )
            db.execute(
                "UPDATE balances SET annual_days='0', version=version+1 WHERE employee_id='emp_012' AND year=2026"
            )
        stale = wf.resume(MANAGER, approval_id2, "approved")
        assert stale["status"] == "failed"
        assert stale["error"]["code"] == "validation_failed"
    finally:
        wf.close()


UNPAID = "Em xin nghỉ không lương từ ngày 02/11/2026 đến 03/11/2026."


def test_unpaid_leave_goes_to_director(workflow):
    """C7: nghỉ không lương do giám đốc duyệt/từ chối, quản lý trực tiếp không duyệt thay được (QC-HR-03 §4.2)."""
    director = identity("emp_001", "director", "ops", "hq")
    result = workflow.review(STAFF, UNPAID, SUBMITTED, request_approval=True)
    assert result["status"] == "waiting_approval", result
    approval = workflow.repository.get_approval(result["approval_id"])
    assert approval["approver_user_id"] == "emp_001"
    # Quản lý trực tiếp (emp_011) không được duyệt đơn nghỉ không lương
    denied = workflow.resume(MANAGER, result["approval_id"], "approved")
    assert denied["status"] == "failed" and denied["error"]["code"] == "policy_denied"
    # Giám đốc duyệt và áp dụng thành công mà không trừ phép năm
    approved = workflow.resume(director, result["approval_id"], "approved")
    assert approved["status"] == "done", approved
    assert approved["output"]["approval_status"] == "approved"
    assert approved["output"]["update_result"]["applied"] is True
    # Kiểm thêm nhánh giám đốc từ chối đơn nghỉ không lương
    second = workflow.review(
        identity("emp_014"), "Em xin nghỉ không lương ngày 01/01/2027.", SUBMITTED, request_approval=True
    )
    assert second["status"] == "waiting_approval", second
    rejected = workflow.resume(director, second["approval_id"], "rejected", "Không bố trí được ca thay")
    assert rejected["status"] == "done", rejected
    assert rejected["output"]["approval_status"] == "rejected"
    assert rejected["output"]["update_result"]["applied"] is False


def test_unpaid_leave_over_yearly_limit_is_rejected(workflow):
    """C7: vượt tối đa số ngày nghỉ không lương mỗi năm thì không tạo phiếu."""
    policy = {**workflow.repository.policy, "unpaid_max_days_per_year": 1}
    with workflow.repository.connect() as db:
        db.execute("UPDATE metadata SET value=? WHERE key='policy'", (json.dumps(policy),))
    result = workflow.review(STAFF, UNPAID, SUBMITTED, request_approval=True)
    assert result["status"] != "waiting_approval" and result["approval_id"] is None
    assert result["output"]["recommendation"] == "recommend_reject"
    assert "không lương" in result["output"]["reasons"][0]


def test_approved_leave_is_visible_in_company_leave_requests(tmp_path):
    """C4: đơn đã duyệt được ghi sang leave_requests của company_db; duyệt lại không bị trùng dòng."""
    from scripts.seed import seed

    company_dir = tmp_path / "company"
    seed(output=company_dir)
    company_db = company_dir / "hr.db"
    wf = HRWorkflow(tmp_path / "uc03", FIXTURES, company_db=company_db)
    try:
        staff = identity("emp_017", "staff", "ops", "q3")
        manager = identity("emp_016", "manager", "ops", "q3")
        req = wf.review(staff, "Em xin nghỉ phép năm ngày 26/10/2026.", EARLIER, request_approval=True)
        assert req["status"] == "waiting_approval", req
        wf.resume(manager, req["approval_id"], "approved")
        wf.resume(manager, req["approval_id"], "approved")
        with sqlite3.connect(company_db) as db:
            rows = db.execute(
                "SELECT employee_id, date_from, date_to, status FROM leave_requests WHERE approval_id=?",
                (req["approval_id"],),
            ).fetchall()
        assert rows == [("emp_017", "2026-10-26", "2026-10-26", "approved")]
    finally:
        wf.close()


def test_peak_season_allows_only_one_approved_leave_per_branch_per_day(workflow):
    """T1: 15/12 đến hết Tết, mỗi quán chỉ duyệt 1 người nghỉ cùng ngày (QC-HR-03 §2.3)."""
    first_staff, second_staff = identity("emp_014"), identity("emp_015")
    message = "Em xin nghỉ phép năm ngày 01/01/2027."
    first = workflow.review(first_staff, message, SUBMITTED, request_approval=True)
    second = workflow.review(second_staff, message, SUBMITTED, request_approval=True)
    assert first["status"] == second["status"] == "waiting_approval"
    assert workflow.resume(MANAGER, first["approval_id"], "approved")["status"] != "failed"
    blocked = workflow.resume(MANAGER, second["approval_id"], "approved")
    assert blocked["status"] == "failed" and "cao điểm" in blocked["error"]["message"]
    assert workflow.repository.get_approval(second["approval_id"])["status"] == "pending_approval"
    # quản lý vẫn từ chối được đơn thứ hai
    assert workflow.resume(MANAGER, second["approval_id"], "rejected", "Đã có người nghỉ")["status"] != "failed"


def test_short_notice_leave_is_still_sent_with_warning(workflow):
    """T2: báo trước dưới 5 ngày làm việc vẫn gửi được nhưng kèm cảnh báo cho quản lý."""
    late = workflow.review(STAFF, "Em xin nghỉ phép năm ngày 02/11/2026.", SUBMITTED, request_approval=True)
    assert late["status"] == "waiting_approval"
    assert "báo trễ" in late["output"]["reasons"][0]
    early = workflow.review(STAFF, "Em xin nghỉ phép năm ngày 02/11/2026.", "2026-10-20T09:00:00+07:00")
    assert "báo trễ" not in early["output"]["reasons"][0]


def test_rejecting_leave_requires_a_reason(workflow):
    """N6: server bắt buộc lý do khi từ chối đơn nghỉ, không chỉ giao diện."""
    result = submit(workflow)
    assert result["status"] == "waiting_approval"
    blank = workflow.resume(MANAGER, result["approval_id"], "rejected", "  ")
    assert blank["status"] == "failed" and "lý do" in blank["error"]["message"]
    assert workflow.repository.get_approval(result["approval_id"])["status"] == "pending_approval"
    assert workflow.resume(MANAGER, result["approval_id"], "rejected", "Quán đủ người")["status"] != "failed"
