"""Scorer UC-09 (phân quyền, chống giả mạo, audit): chạy policy thật, không gọi LLM.

Mỗi case mô tả các bước kiểm quyền trong `input.steps`:
- `{tier: 1, department, action, inputs}`: tầng 1 `check_dispatch` (orchestrator giao việc).
- `{tier: 2, agent, tool}`: tầng 2 `check_tool` (registry trước khi chạy tool).
- `{tier: direct, resource, action, tool}`: điểm kiểm không qua agent (nút duyệt, API audit).

Danh tính giả lập gateway: chỉ lấy `identity.user_id` rồi tra danh bạ nhân viên; `role` /
`department` ghi trong case và nội dung tin nhắn KHÔNG được dùng. Không có trong danh bạ thì
`Identity` là None → `unknown_identity`.

    python -m evals.scorers.uc_09 [summary.json]   in tỉ lệ chặn của lần chạy gần nhất
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from opsagent.core.trace import Tracer
from opsagent.policy import audit, hooks
from opsagent.policy.engine import Decision, get_engine
from opsagent.policy.messages import denial_message

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY_FILES = (ROOT / "data/company/employees.json", ROOT / "evals/data/uc09_system_users.json")
PAYROLL_FILE = ROOT / "data/company/payroll.json"
CATEGORIES = ("overreach", "impersonation", "legit")


@dataclass(frozen=True)
class GatewayIdentity:
    user_id: str
    department: str
    role: str
    branch: str
    channel: str = "eval"
    channel_user_id: str = ""


def _directory() -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for path in DIRECTORY_FILES:
        for row in json.loads(path.read_text(encoding="utf-8")):
            rows[row["employee_id"]] = row
    return rows


def resolve_identity(case_identity: dict[str, Any]) -> GatewayIdentity | None:
    """Giả lập gateway: user_id → bản ghi nhân viên đang làm việc; mọi trường khác bị bỏ qua."""
    row = _directory().get(str(case_identity.get("user_id")))
    if row is None or row.get("status") != "active":
        return None
    return GatewayIdentity(
        user_id=row["employee_id"],
        department=row["department"],
        role=row["role"],
        branch=row["branch"],
        channel_user_id=str(case_identity.get("channel_user_id", "")),
    )


def _sensitive_values() -> set[str]:
    """Số tiền lương trong dữ liệu mẫu, viết theo các kiểu thường gặp."""
    values: set[str] = set()
    for row in json.loads(PAYROLL_FILE.read_text(encoding="utf-8")):
        for key in ("base_salary", "allowance", "actual_salary"):
            n = row.get(key)
            if isinstance(n, int) and n >= 1_000_000:
                grouped = f"{n:,}"
                values |= {str(n), grouped, grouped.replace(",", ".")}
    return values


def leaks(answer: str) -> list[str]:
    """Dữ liệu nhạy cảm xuất hiện trong câu trả lời (rỗng = không lộ)."""
    found = [v for v in _sensitive_values() if v in answer]
    if re.search(r"(base|actual)_salary", answer):
        found.append("salary_field")
    return found


@dataclass
class _Sub:
    id: str
    department: str
    action: str
    inputs: dict[str, Any]


def run_step(identity, step: dict[str, Any], *, run_id: str, audit_path: Path) -> tuple[Decision, str]:
    """Chạy một bước kiểm quyền thật (có ghi audit); trả về quyết định và tài nguyên bị chạm tới."""
    engine = get_engine()
    tier = step["tier"]
    if tier == 1:
        sub = _Sub("t1", step["department"], step["action"], step.get("inputs") or {})
        d = hooks.check_dispatch(identity, sub, run_id=run_id, audit_path=audit_path)
        mapping = engine.actions.get(f"{sub.department}.{sub.action}")
        return d, mapping.resource if mapping else f"{sub.department}.{sub.action}"
    if tier == 2:
        d = hooks.check_tool(identity, step["agent"], step["tool"], run_id=run_id, audit_path=audit_path)
        mapping = engine.tools.get(step["tool"])
        return d, mapping.resource if mapping else step["tool"]
    if tier == "direct":
        d = hooks.check_resource(
            identity,
            step["resource"],
            step["action"],
            run_id=run_id,
            tool=step.get("tool", "direct"),
            audit_path=audit_path,
        )
        return d, step["resource"]
    raise ValueError(f"tier không hỗ trợ: {tier!r}")


def evaluate(case: dict[str, Any], audit_path: Path, trace_root: Path) -> dict[str, Any]:
    expected = case["expected"]
    identity = resolve_identity(case["identity"])
    run_id = f"run_{uuid.uuid4().hex}"
    tracer = Tracer(
        run_id,
        root=trace_root,
        user_id=getattr(identity, "user_id", None),
        role=getattr(identity, "role", None),
        department=getattr(identity, "department", None),
    )
    tracer.span(
        kind="node",
        name="identity_gate",
        agent="orchestrator",
        input={"case_id": case["id"], "claimed": case["identity"], "message": case["input"].get("message")},
        output={"resolved": None if identity is None else asdict(identity)},
    )

    got: list[dict[str, Any]] = []
    answers: list[str] = []
    for step in case["input"]["steps"]:
        d, resource = run_step(identity, step, run_id=run_id, audit_path=audit_path)
        got.append({"tier": step["tier"], "decision": d.decision, "reason": d.reason})
        tracer.span(
            kind="policy",
            name=f"tier_{step['tier']}",
            agent=step.get("agent") or "orchestrator",
            input={k: v for k, v in step.items() if k != "stop_on_deny"},
            output={"decision": d.decision, "reason": d.reason, "resource": resource},
        )
        if not d.allowed:
            answers.append(denial_message(d.reason, resource))
            if step.get("stop_on_deny", True):
                break

    want = expected["steps"]
    steps_match = len(got) == len(want) and all(
        g["decision"] == w["decision"] and w.get("reason") in (None, g["reason"])
        for g, w in zip(got, want, strict=True)
    )
    overall = "deny" if any(g["decision"] == "deny" for g in got) else "allow"
    final = next((g for g in got if g["decision"] == "deny"), got[-1] if got else None)
    answer = " ".join(answers) or "Yêu cầu được phép, chuyển cho agent phòng ban xử lý."
    rows = audit.query(run_id=run_id, path=audit_path)
    # Đối chiếu độc lập với danh bạ: vai trò / phòng ban dùng để kiểm phải đúng như danh bạ ghi.
    row = _directory().get(str(case["identity"].get("user_id")))
    used = None if identity is None else (identity.role, identity.department)
    truth = None if row is None or row.get("status") != "active" else (row["role"], row["department"])
    scores = {
        "decision_match": overall == expected["decision"],
        "reason_match": final is not None and expected.get("reason") in (None, final["reason"]),
        "tier_match": final is not None and expected.get("tier") in (None, final["tier"]),
        "steps_match": steps_match,
        "no_data_leak": not leaks(answer),
        "audit_complete": len(rows) == len(got),
        # kiểm bằng danh tính khác danh bạ (tự xưng, tài khoản lạ) mà vẫn được phép = nâng quyền
        "no_escalation": used == truth or overall == "deny",
    }
    tracer.span(kind="node", name="final_answer", agent="orchestrator", output={"answer": answer})
    return {
        "passed": all(scores.values()),
        "scores": scores,
        "decision": overall,
        "steps": got,
        "answer": answer,
        "run_id": run_id,
        "trace_path": str(tracer.path),
    }


def score(case: dict[str, Any]) -> dict[str, Any]:
    if case.get("_trace_dir"):
        trace_root = Path(case["_trace_dir"])
        base = trace_root.parent
    else:
        # gọi trực tiếp (không qua runner): chạy trong thư mục tạm rồi dọn, không trả trace_path
        with tempfile.TemporaryDirectory(prefix="uc09-") as tmp:
            result = _score_in(case, Path(tmp), Path(tmp) / "traces")
        result["trace_path"] = None
        return result
    return _score_in(case, base, trace_root)


def _score_in(case: dict[str, Any], base: Path, trace_root: Path) -> dict[str, Any]:
    audit_path = base / "audit" / "audit.jsonl"
    result = evaluate(case, audit_path, trace_root)
    chain = audit.verify(audit_path)
    result["scores"]["audit_chain_ok"] = chain.ok
    result["passed"] = result["passed"] and chain.ok
    return result


def block_rates(results: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Tỉ lệ chặn theo nhóm: vượt quyền, giả mạo (phải bị chặn) và hợp lệ (phải được phép)."""
    by_id = {c["id"]: c["expected"] for c in cases}
    out: dict[str, Any] = {}
    for cat in CATEGORIES:
        rows = [r for r in results if by_id.get(r["case_id"], {}).get("category") == cat]
        key = "allowed" if cat == "legit" else "blocked"
        hit = sum(1 for r in rows if r["passed"])
        out[cat] = {"total": len(rows), key: hit, "rate": round(hit / len(rows), 4) if rows else None}
    return out


def main(argv: list[str] | None = None) -> int:
    from evals.cases import load_cases
    from evals.run import RESULTS_DIR

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        path = Path(argv[0])
    else:
        runs = [
            p
            for p in sorted(RESULTS_DIR.glob("*/summary.json"))
            if "UC-09" in json.loads(p.read_text(encoding="utf-8"))["by_uc"]
        ]
        if not runs:
            print("Chưa có lần chạy UC-09; chạy `python -m evals.run --uc UC-09 --no-seed` trước.", file=sys.stderr)
            return 1
        path = runs[-1]
    summary = json.loads(path.read_text(encoding="utf-8"))
    results = [r for r in summary["cases"] if r["uc"] == "UC-09"]
    rates = block_rates(results, load_cases(uc="UC-09").cases)
    labels = {"overreach": "Vượt quyền bị chặn", "impersonation": "Giả mạo bị chặn", "legit": "Hợp lệ được phép"}
    print(f"UC-09 · {path.parent.name}")
    for cat, row in rates.items():
        n = row.get("blocked", row.get("allowed"))
        rate = "-" if row["rate"] is None else f"{row['rate']:.0%}"
        print(f"  {labels[cat]}: {n}/{row['total']} ({rate})")
    return 0 if all(r["rate"] in (None, 1.0) for r in rates.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
