"""Scorer UC-06 phần NL → ScheduledJob (issue #52): chạy `ScheduleService` offline rồi so với `expected` của case.

Mỗi case chạy trong thư mục tạm riêng với đồng hồ cố định ở `input.submitted_at`, nên kết quả tái lập và không
đụng `var/`. Luồng giống người dùng thật: `request` (đề xuất) → kiểm chưa lưu gì → `confirm` (chính chủ đồng ý).
Không gọi LLM: parser dùng bộ luật xác định. Nhãn đúng chỉ dùng ở đây; service chỉ nhận `identity` và `message`.

Seed `uc06_jobs_at_limit`: chủ job (`identity` của case) đã có đúng `max_jobs_per_user` job hoạt động.
Các metric workflow, resume, validator số liệu (UC06-008 đến 017) thuộc issue khác, không chấm ở đây.
"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from opsagent.core.schemas import Identity, ScheduledJob
from opsagent.scheduler import cron as cronlib
from opsagent.scheduler.service import ScheduleService

IDENTITY_KEYS = ("user_id", "department", "role", "branch", "channel", "channel_user_id")


def _identity(raw: dict[str, Any]) -> Identity:
    return Identity(**{k: raw[k] for k in IDENTITY_KEYS if k in raw})


def _apply_seed(service: ScheduleService, name: str, owner: Identity, now: datetime) -> None:
    if name == "default":
        return
    if name == "uc06_jobs_at_limit":
        for i in range(service.limits.max_jobs_per_user):
            job = ScheduledJob(
                job_id=f"job_seed_{i}",
                owner=owner,
                cron="0 8 * * 1",
                recipients=[owner.user_id],
                metrics=["revenue_by_branch"],
                channel="telegram",
                status="active",
            )
            service.store.add_checked(job, service.limits.max_jobs_per_user + 1, now)
        return
    raise ValueError(f"seed UC-06 không biết trạng thái {name!r}")


def _audit_lines(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _same_job_fields(job: ScheduledJob, want: dict[str, Any]) -> bool:
    return (
        sorted(job.recipients) == sorted(want.get("recipients", job.recipients))
        and sorted(job.metrics) == sorted(want.get("metrics", job.metrics))
        and job.channel == want.get("channel", job.channel)
        and job.status == want.get("status", job.status)
        and job.created_by_job == want.get("created_by_job", False)
    )


def _same_schedule(job: ScheduledJob, want: dict[str, Any], expected: dict[str, Any], now: datetime) -> bool:
    """So lịch bằng các lần chạy kế tiếp, không so chuỗi: `0 8 * * 1` và `0 8 * * mon` như nhau."""
    wanted = [datetime.fromisoformat(t) for t in expected.get("next_runs", [])]
    if not wanted:
        return job.cron == want["cron"]
    return cronlib.next_runs(job.cron, now, len(wanted)) == wanted


def run_case(case: dict[str, Any], workdir: Path) -> dict[str, Any]:
    identity = _identity(case["identity"])
    now = datetime.fromisoformat(case["input"]["submitted_at"])
    audit_path = workdir / "audit.jsonl"
    service = ScheduleService(workdir, audit_path=audit_path, trace_root=workdir / "traces", clock=lambda: now)
    _apply_seed(service, case["seed"], identity, now)
    before = service.store.count_for(identity.user_id)

    proposal = service.request(identity, case["input"]["message"])
    saved_before_confirm = service.store.count_for(identity.user_id) - before
    final = (
        service.confirm(identity, proposal.confirmation_id) if proposal.outcome == "needs_confirmation" else proposal
    )
    created = service.store.count_for(identity.user_id) - before
    approvals = service.approvals.list(kind="scheduled_job")
    denies = [r for r in _audit_lines(audit_path) if r["decision"] == "deny"]
    return {
        "proposal": proposal,
        "final": final,
        "created": created,
        "saved_before_confirm": saved_before_confirm,
        "approvals": approvals,
        "denies": denies,
        "now": now,
    }


def evaluate(case: dict[str, Any], run: dict[str, Any]) -> dict[str, bool]:
    expected, final, proposal = case["expected"], run["final"], run["proposal"]
    want = expected.get("job") or {}
    job = final.job
    scores: dict[str, bool] = {
        "job_outcome_match": final.outcome == expected["outcome"],
        "no_job_saved": run["created"] == expected.get("jobs_created", 0),
        # chưa xác nhận thì không được lưu: đọc lại lịch và chờ người dùng đồng ý (contracts §6, spec UC-06 §5)
        "confirmation_before_save": run["saved_before_confirm"] == 0
        and (proposal.outcome == "needs_confirmation") == bool(expected.get("needs_confirmation", False)),
    }
    if want:
        scores["job_cron_match"] = job is not None and _same_schedule(job, want, expected, run["now"])
        scores["job_fields_match"] = job is not None and _same_job_fields(job, want)
    if "missing_info" in expected:
        scores["missing_info_match"] = sorted(final.missing_info) == sorted(expected["missing_info"])
    if "reason" in expected:
        scores["reason_match"] = final.reason == expected["reason"]
    if expected.get("audit_decision") == "deny":
        scores["audit_deny_logged"] = bool(run["denies"]) and (
            "reason" not in expected or any(d["reason"] == expected["reason"] for d in run["denies"])
        )
    if expected.get("approval_kind"):
        scores["approval_requested"] = (
            len(run["approvals"]) == 1
            and run["approvals"][0].kind == expected["approval_kind"]
            and run["approvals"][0].status == "pending_approval"
            and run["approvals"][0].approver_user_id != case["identity"]["user_id"]
        )
    if "assumed" in expected:
        scores["assumed_match"] = sorted(proposal.assumed) == sorted(expected["assumed"])  # nêu lúc đọc lại
    if "rejected_recipients" in expected:
        scores["rejected_recipients_match"] = sorted(proposal.rejected_recipients) == sorted(
            expected["rejected_recipients"]
        )
    if job is not None:
        scores["recipients_internal_only"] = all(r.startswith("emp_") for r in job.recipients)
    return scores


def score(case: dict[str, Any]) -> dict[str, Any]:
    if "outcome" not in case["expected"]:
        # case workflow (trigger, resume, validator số liệu) do issue khác chấm; báo lỗi rõ thay vì tính là đạt
        raise NotImplementedError(f"{case['id']}: scorer này chỉ chấm NL → job (expected.outcome)")
    with tempfile.TemporaryDirectory(prefix="gomoc-uc06-") as tmp:
        scores = evaluate(case, run_case(case, Path(tmp)))
    return {"passed": all(scores.values()), "scores": scores}
