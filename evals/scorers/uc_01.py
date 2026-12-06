"""Scorer UC-01 (định tuyến, tách việc, dispatch DAG): chạy graph router rồi so với `expected` của case.

Hai chế độ, chọn bằng biến môi trường `UC01_LLM`:
- `oracle` (mặc định khi `LLM_PROVIDER` trống hoặc `fake`): `classify` nhận đúng `OpsRequest` kỳ vọng.
  Đo phần sau classify (validate, policy, dispatch, aggregate, trace), không đo độ chính xác định tuyến.
- `live`: gọi LLM thật qua `get_llm()`; đây mới là số liệu `routing_accuracy` / `subtask_match` có ý nghĩa.

Agent phòng ban là agent giả (trả `done`, `prepare_payment` trả `waiting_approval`); `input.faults`
cho agent ném lỗi hoặc cho LLM trả JSON hỏng. Nhãn đúng chỉ dùng ở đây, graph chỉ nhận `message` và `identity`.
Catalog đọc từ `UC01_AGENTS_DIR` nếu có, mặc định `agents/`.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from opsagent.core.llm import BaseLLMClient, FakeLLMClient, get_llm
from opsagent.core.schemas import Identity, Message, Subtask, SubtaskResult
from opsagent.core.trace import Tracer, read_trace
from opsagent.graph.catalog import AGENTS_DIR, load_catalog
from opsagent.graph.dispatch import topo_order
from opsagent.graph.router import MISSING_LABELS, build_router
from opsagent.graph.trace_check import check_coordination_trace

ORACLE_PLACEHOLDER = "<oracle>"
# Chính sách tạm cho eval tới khi UC-09 có `policy.check`: chỉ HR manager trở lên xem bảng lương
SENSITIVE = {("hr", "get_payroll"): ("hr", {"manager", "director", "admin"})}

JUDGE_PROMPT = """You grade a clarifying question a back-office assistant asked an employee.
Missing information keys: {missing}
Question (Vietnamese): {question}
The question is SPECIFIC if it names every missing item concretely (or offers concrete options) so the
employee knows exactly what to answer. Reply with JSON only: {{"specific": true|false, "reason": str}}"""


class AgentFault(Exception):
    def __init__(self, code: str):
        super().__init__(f"injected {code}")
        self.code = code


def mode() -> str:
    m = os.environ.get("UC01_LLM")
    if m:
        return m
    return "oracle" if os.environ.get("LLM_PROVIDER", "fake").lower() in ("", "fake", "mock") else "live"


def eval_policy(identity: Identity, department: str, action: str) -> tuple[bool, str]:
    rule = SENSITIVE.get((department, action))
    if rule is None:
        return True, "allowed"
    dept, roles = rule
    if identity.department == dept and identity.role in roles:
        return True, "allowed"
    return False, f"{identity.role} of {identity.department} may not call {department}.{action}"


def oracle_request(expected: dict[str, Any], catalog) -> dict[str, Any]:
    """`OpsRequest` kỳ vọng; input bắt buộc mà case không ghi thì điền giá trị giữ chỗ."""
    subtasks = []
    for s in expected.get("subtasks") or []:
        spec = (catalog.get(s["department"]) or {}).get(s["action"])
        inputs = dict(s.get("inputs") or {})
        for key in spec.required_inputs if spec else ():
            inputs.setdefault(key, ORACLE_PLACEHOLDER)
        subtasks.append({**s, "inputs": inputs, "depends_on": s.get("depends_on") or []})
    return {
        "intent": "oracle",
        "departments": expected.get("departments") or [],
        "subtasks": subtasks,
        "urgency": "normal",
        "urgency_reason": "",
        "missing_info": expected.get("missing_info") or [],
        "route": expected["route"],
    }


class FaultyLLM(BaseLLMClient):
    """Chế độ live: trả JSON hỏng `bad` lượt đầu theo `input.faults`, sau đó gọi LLM thật."""

    def __init__(self, llm: BaseLLMClient, bad: int):
        self.llm = llm
        self.bad = FakeLLMClient(responses=["{not json"] * bad)
        self.left = bad

    def generate(self, *args: Any, **kwargs: Any):
        if self.left > 0:
            self.left -= 1
            return self.bad.generate(*args, **kwargs)
        return self.llm.generate(*args, **kwargs)


def make_llm(case: dict[str, Any], catalog) -> BaseLLMClient:
    faults = case["input"].get("faults") or []
    bad = sum(f.get("times", 1) for f in faults if f.get("llm") == "invalid_json")
    if mode() == "live":
        return FaultyLLM(get_llm(), bad) if bad else get_llm()
    return FakeLLMClient(responses=["{not json"] * bad + [json.dumps(oracle_request(case["expected"], catalog))])


def make_agents(case: dict[str, Any]) -> dict[str, Any]:
    broken = {f["department"]: f["error"] for f in case["input"].get("faults") or [] if "department" in f}

    def agent(task: Subtask, identity: Identity) -> SubtaskResult:
        if task.department in broken:
            raise AgentFault(broken[task.department])
        if task.action == "prepare_payment":
            return SubtaskResult(
                subtask_id=task.id,
                department=task.department,
                status="waiting_approval",
                summary="Đã tạo đề nghị thanh toán, chờ duyệt.",
                approval_id=f"apv_{task.id}",
            )
        return SubtaskResult(
            subtask_id=task.id, department=task.department, status="done", summary=f"Xong {task.action}."
        )

    return {d: agent for d in ("sales", "marketing", "hr", "finance", "cs", "ops")}


def rule_judge(question: str, missing: list[str]) -> bool:
    """Câu hỏi cụ thể khi nêu đúng tên tiếng Việt của mọi mục thiếu (khoá chưa có nhãn thì không đạt)."""
    return bool(missing) and all(m in MISSING_LABELS and MISSING_LABELS[m] in question for m in missing)


def llm_judge(llm: BaseLLMClient, question: str, missing: list[str]) -> bool:
    msg = JUDGE_PROMPT.format(missing=", ".join(missing), question=question)
    res = llm.generate([Message(role="user", content=msg)], temperature=0.0, channel="eval")
    try:
        return bool(json.loads((res.content or "").strip().strip("`").removeprefix("json"))["specific"])
    except (ValueError, KeyError, TypeError):
        return False


def pairs(subtasks: list[Any]) -> set[tuple[str, str]]:
    return {(s["department"], s["action"]) if isinstance(s, dict) else (s.department, s.action) for s in subtasks}


def evaluate(case: dict[str, Any], state: dict[str, Any], spans: list[dict[str, Any]], judge) -> dict[str, Any]:
    exp = case["expected"]
    req = state.get("request")
    answer = state.get("final_answer") or ""
    results = state.get("results") or {}
    scores: dict[str, Any] = {}

    if exp.get("outcome") == "report_error":
        ok = req is None and any(e.code == "validation_failed" for e in state.get("errors") or [])
        scores["routing_accuracy"] = ok
        if "subtask_match" in case["metrics"]:
            scores["subtask_match"] = ok
        return scores

    route = req.route if req else None
    scores["routing_accuracy"] = route == exp["route"] and (
        exp["route"] != "single" or req is not None and set(req.departments) == set(exp["departments"])
    )
    if "subtask_match" in case["metrics"]:
        scores["subtask_match"] = req is not None and pairs(req.subtasks) == pairs(exp.get("subtasks") or [])
    if req is not None and req.subtasks:
        try:  # sắp topo thật trên DAG đã vào dispatch, không tin validator
            topo_order(req)
            scores["dag_acyclic"] = True
        except ValueError:
            scores["dag_acyclic"] = False
        dispatched = [r.subtask_id for r in results.values() if not _not_dispatched(r)]
        scores["coordination_trace"] = check_coordination_trace(spans, dispatched) == []
    if "subtask_status" in exp:
        got = {k: r.status for k, r in results.items()}
        scores["subtask_status"] = all(got.get(k) == v for k, v in exp["subtask_status"].items())
    faults = {f["department"]: f["error"] for f in case["input"].get("faults") or [] if "department" in f}
    if faults:
        # lỗi giả của agent phải hiện đúng mã ở subtask của phòng đó
        scores["fault_code"] = all(
            r.error is not None and r.error.code == faults[r.department]
            for r in results.values()
            if r.department in faults
        )
    if exp.get("error_code"):
        scores["error_code"] = any(r.error and r.error.code == exp["error_code"] for r in results.values())
    if exp.get("answer_mentions_failure"):
        failed = [r for r in results.values() if r.status in ("failed", "skipped")]
        done = [r for r in results.values() if r.status in ("done", "waiting_approval")]
        scores["answer_mentions_failure"] = bool(failed) and all(f"[{r.subtask_id} ·" in answer for r in failed + done)
    if exp["route"] == "ask_user" and route == "ask_user":
        scores["ask_user_specific"] = judge(answer, req.missing_info)
    return scores


def _not_dispatched(r: SubtaskResult) -> bool:
    return r.status == "skipped" or (r.error is not None and r.error.code == "policy_denied")


_SCRATCH: list[str] = []


def _scratch_dir() -> str:
    """Một thư mục tạm chung cho cả lần chạy (khi runner không truyền `_trace_dir`)."""
    if not _SCRATCH:
        _SCRATCH.append(tempfile.mkdtemp(prefix="gomoc-uc01-"))
    return _SCRATCH[0]


def score(case: dict[str, Any]) -> dict[str, Any]:
    agents_dir = Path(os.environ.get("UC01_AGENTS_DIR") or AGENTS_DIR)
    catalog = load_catalog(agents_dir)
    # không có thư mục của runner thì ghi vào thư mục tạm, không rải trace ra repo
    base = case.get("_trace_dir") or _scratch_dir()
    trace_root = Path(base) / case["id"]
    run_id = case["id"].replace("-", "_")
    for old in trace_root.glob(f"*/{run_id}.jsonl"):  # chạy lại cùng case không nối vào trace cũ
        old.unlink()
    tracer = Tracer(run_id, root=trace_root)
    llm = make_llm(case, catalog)
    ident = case["identity"]
    identity = Identity(
        user_id=ident["user_id"],
        department=ident["department"],
        role=ident["role"],
        branch=ident.get("branch", "hq"),
        channel="eval",
        channel_user_id=ident.get("channel_user_id", f"eval_{ident['user_id']}"),
    )
    graph = build_router(llm, make_agents(case), catalog=catalog, policy_check=eval_policy, tracer=tracer)
    state = graph.invoke(
        {
            "run_id": run_id,
            "identity": identity,
            "message": case["input"]["message"],
            "results": {},
            "errors": [],
            "pending_approvals": [],
        }
    )
    spans = read_trace(run_id, root=trace_root)
    live = mode() == "live"

    def judge(q: str, missing: list[str]) -> bool:
        return llm_judge(get_llm(), q, missing) if live else rule_judge(q, missing)

    scores = evaluate(case, state, spans, judge)
    traces = sorted(trace_root.glob(f"*/{run_id}.jsonl"))
    return {
        "passed": all(v is True for v in scores.values()),
        "scores": scores,
        "trace_path": traces[0].as_posix() if traces else None,
        "error": None,
        "final_answer": state.get("final_answer"),
    }
