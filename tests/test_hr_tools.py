"""Registry, policy and approval invariants for UC-03."""

import hashlib
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from opsagent.hr.repository import HRRepository
from opsagent.hr.schemas import HRFailure
from opsagent.hr.tools import HRTools
from opsagent.hr.trace import Trace
from opsagent.hr.validation import skill_matches, validate_leave_decision

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo(tmp_path):
    repository = HRRepository(tmp_path / "hr.db", ROOT / "data/hr")
    repository.seed()
    return repository


def who(repo, employee_id="emp_012"):
    employee = repo.employee(employee_id)
    return {
        "user_id": employee_id,
        **{k: employee[k] for k in ["department", "role", "branch"]},
        "channel": "eval",
        "channel_user_id": f"eval-{employee_id}",
    }


def proposal(repo, request_id="test-request"):
    return {
        "request_id": request_id,
        "employee_id": "emp_012",
        "date_from": "2026-11-02",
        "date_to": "2026-11-02",
        "session": "full_day",
        "leave_type": "annual",
        "requested_days": "1",
        "recommendation": "recommend_approve",
        "missing_info": [],
        "evidence_refs": ["shift:emp_012-2026-11-02-day"],
        "policy_version": repo.policy["policy_version"],
        "context_version": repo.context_version("emp_012", "2026-11-02", "2026-11-02"),
    }


def test_allowlist_identity_and_employee_scope(repo):
    tools = HRTools(repo)
    identity = who(repo)
    assert (
        tools.call("get_employee", identity, employee_id="emp_012")["employee_id"]
        == "emp_012"
    )
    assert (
        tools.call("get_employee", identity, employee_id="emp_014")["error"]["code"]
        == "policy_denied"
    )
    assert tools.call("get_payroll", identity)["error"]["code"] == "policy_denied"
    assert (
        tools.call(
            "get_employee", identity | {"role": "director"}, employee_id="emp_014"
        )["error"]["code"]
        == "policy_denied"
    )
    manager = who(repo, "emp_011")
    assert (
        tools.call("get_employee", manager, employee_id="emp_012")["employee_id"]
        == "emp_012"
    )
    assert "salary" not in tools.call("get_employee", manager, employee_id="emp_012")


def test_branch_reads_filter_staff(repo):
    tools = HRTools(repo)
    parameters = {"branch": "q1", "date_from": "2026-11-02", "date_to": "2026-11-09"}
    assert {
        r["employee_id"]
        for r in tools.call("get_shift_schedule", who(repo), **parameters)["shifts"]
    } == {"emp_012"}
    assert {
        r["employee_id"]
        for r in tools.call("get_attendance", who(repo), **parameters)["records"]
    } == {"emp_012"}
    assert (
        len(tools.call("get_attendance", who(repo, "emp_002"), **parameters)["records"])
        == 20
    )
    assert (
        tools.call("get_attendance", who(repo), **(parameters | {"branch": "q3"}))[
            "error"
        ]["code"]
        == "policy_denied"
    )


def test_timeout_retries_bounded_and_errors_not_guessed(repo):
    tools = HRTools(repo, timeout=0.01)
    attempts = []

    def slow(identity, **kwargs):
        attempts.append(True)
        time.sleep(0.04)
        return {"annual_days": "999"}

    tools.handlers["get_leave_balance"] = slow
    result = tools.call(
        "get_leave_balance", who(repo), employee_id="emp_012", year=2026
    )
    assert result["error"]["code"] == "tool_timeout"
    assert "annual_days" not in result
    assert len(attempts) == 3

    def broken(identity, **kwargs):
        raise RuntimeError("private database detail")

    tools.handlers["get_leave_balance"] = broken
    result = tools.call(
        "get_leave_balance", who(repo), employee_id="emp_012", year=2026
    )
    assert result["error"]["code"] == "tool_error"
    assert "private" not in str(result)


def test_approval_required_designated_manager_and_write_once(repo):
    identity = who(repo)
    approval = repo.create_approval("run_test", identity, proposal(repo))
    assert (
        repo.create_approval("run_test", identity, proposal(repo))["approval_id"]
        == approval["approval_id"]
    )
    tools = HRTools(repo)
    assert (
        tools.call("update_leave", identity, approval_id=approval["approval_id"])[
            "error"
        ]["code"]
        == "policy_denied"
    )
    with pytest.raises(HRFailure):
        repo.decide_approval(approval["approval_id"], who(repo, "emp_002"), "approved")
    repo.decide_approval(approval["approval_id"], who(repo, "emp_011"), "approved")
    first = tools.call("update_leave", identity, approval_id=approval["approval_id"])
    second = tools.call("update_leave", identity, approval_id=approval["approval_id"])
    assert first["applied"] and not first["already_applied"]
    assert second["already_applied"]
    assert repo.balances("emp_012", 2026)["annual_days"] == "4"
    repo.seed()
    assert repo.balances("emp_012", 2026)["annual_days"] == "4"


def test_rejected_and_stale_approvals_never_update(repo):
    identity = who(repo)
    rejected = repo.create_approval(
        "run_rejected", identity, proposal(repo, "request-rejected")
    )
    repo.decide_approval(rejected["approval_id"], who(repo, "emp_011"), "rejected")
    with pytest.raises(HRFailure):
        repo.apply_leave(rejected["approval_id"], identity)
    approved = repo.create_approval(
        "run_stale", identity, proposal(repo, "request-stale")
    )
    repo.decide_approval(approved["approval_id"], who(repo, "emp_011"), "approved")
    with repo.connect() as db:
        db.execute(
            "UPDATE balances SET annual_days='3',version=version+1 WHERE employee_id='emp_012' AND year=2026"
        )
    with pytest.raises(HRFailure, match="changed"):
        repo.apply_leave(approved["approval_id"], identity)
    assert repo.balances("emp_012", 2026)["annual_days"] == "3"
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0


def test_payload_tampering_denied(repo):
    approval = repo.create_approval("run_tamper", who(repo), proposal(repo))
    with repo.connect() as db:
        db.execute(
            "UPDATE approvals SET payload=? WHERE approval_id=?",
            (
                json.dumps(proposal(repo) | {"requested_days": "5"}),
                approval["approval_id"],
            ),
        )
    with pytest.raises(HRFailure, match="changed"):
        repo.decide_approval(approval["approval_id"], who(repo, "emp_011"), "approved")


def test_expired_approval_persists_terminal_state_without_hr_write(repo):
    approval = repo.create_approval("run_expired", who(repo), proposal(repo))
    assert datetime.fromisoformat(approval["expires_at"]) - datetime.fromisoformat(
        approval["created_at"]
    ) == timedelta(hours=repo.policy["approval_ttl_hours"])
    with repo.connect() as db:
        db.execute(
            "UPDATE approvals SET expires_at=? WHERE approval_id=?",
            (
                (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                approval["approval_id"],
            ),
        )
    with pytest.raises(HRFailure, match="expired"):
        repo.decide_approval(approval["approval_id"], who(repo, "emp_011"), "approved")
    assert repo.get_approval(approval["approval_id"])["status"] == "expired"
    with pytest.raises(HRFailure):
        repo.apply_leave(approval["approval_id"], who(repo))
    assert repo.balances("emp_012", 2026)["annual_days"] == "5"
    with repo.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0


def test_trace_redaction_and_audit_chain(repo, tmp_path):
    trace = Trace(tmp_path / "traces")
    tools = HRTools(repo, trace)
    tools.call("get_employee", who(repo), employee_id="emp_012", run_id="run_trace")
    tools.call("get_employee", who(repo), employee_id="emp_014", run_id="run_trace")
    records = [
        json.loads(line)
        for line in (tmp_path / "traces/audit.jsonl").read_text().splitlines()
    ]
    assert records[0]["decision"] == "allow" and records[1]["decision"] == "deny"
    assert records[1]["prev_hash"] == records[0]["hash"]
    path = next((tmp_path / "traces").glob("*/run_trace.jsonl"))
    assert "gomoc.example" not in path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        trace.event("../escape", "tool", "test")


def test_skill_trigger_false_trigger_contract_and_validator():
    assert skill_matches("Em xin nghỉ phép năm ngày mai")
    assert skill_matches("Tôi cần nghỉ không lương")
    for message in ["Đọc hóa đơn", "Tính lương tháng này", "Rà soát bảng chấm công"]:
        assert not skill_matches(message)
    skill_path = ROOT / "skills/leave-request-review/SKILL.md"
    skill = skill_path.read_text(encoding="utf-8")
    assert len(skill.splitlines()) < 200
    metadata = yaml.safe_load(skill.split("---")[1])
    assert metadata["name"] == "leave-request-review"
    assert metadata["description"]
    assert not (skill_path.parent / "scripts").exists()
    sample = json.loads(
        (skill_path.parent / "examples/leave-review.json").read_text(encoding="utf-8")
    )
    assert validate_leave_decision(sample)["recommendation"] == "recommend_approve"
    with pytest.raises(HRFailure):
        validate_leave_decision(sample | {"requested_days": "-1"})


def test_audit_hash_chain_is_serialized_across_trace_instances(repo, tmp_path):
    root = tmp_path / "shared-traces"
    traces = [Trace(root) for _ in range(4)]
    identity = who(repo)

    def append(index):
        traces[index % 4].audit(f"run_{index}", identity, "get_employee", "allow", "ok")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(append, range(24)))
    lines = (root / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 24
    previous = "0" * 64
    for line in lines:
        record = json.loads(line)
        stored_hash = record.pop("hash")
        assert record["prev_hash"] == previous
        raw = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        assert stored_hash == hashlib.sha256((previous + raw).encode()).hexdigest()
        previous = stored_hash


def test_audit_hash_chain_serializes_concurrent_processes(tmp_path):
    root = tmp_path / "process-traces"
    script = (
        "from opsagent.hr.trace import Trace; import sys; "
        "trace=Trace(sys.argv[1]); "
        "[trace.audit('run_process', {'user_id':'emp_012'}, 'get_employee', 'allow') for _ in range(25)]"
    )
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for _ in range(4)
    ]
    try:
        for process in processes:
            _, stderr = process.communicate(timeout=30)
            assert process.returncode == 0, stderr.decode(errors="replace")
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
    lines = (root / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 100
    previous = "0" * 64
    for line in lines:
        record = json.loads(line)
        stored_hash = record.pop("hash")
        assert record["prev_hash"] == previous
        raw = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        assert stored_hash == hashlib.sha256((previous + raw).encode()).hexdigest()
        previous = stored_hash
