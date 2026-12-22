"""Scorer UC-01 (định tuyến, tách việc, dispatch DAG): chạy graph router rồi so với `expected` của case.

Hai chế độ, chọn bằng biến môi trường `UC01_LLM`:
- `oracle` (mặc định khi `LLM_PROVIDER` trống hoặc `fake`): `classify` nhận sẵn `OpsRequest` kỳ vọng.
- `live`: gọi LLM thật qua `get_llm()`.

Catalog đọc từ `UC01_AGENTS_DIR` nếu có, mặc định `agents/`. Lý do: docs/design-notes.md "Eval định tuyến".

Bản orchestrator chọn bằng `OPSAGENT_ORCHESTRATOR` (như app): `router` (mặc định) chạy graph phân loại; `agent` chạy
`OrchestratorAgent` (AgentLoop với `delegate`, `search_policy`, `propose_schedule`) và chấm theo các lời gọi
`delegate` thay cho `OpsRequest`. Ở `oracle`, LLM giả phát đúng lời gọi `delegate` kỳ vọng của case.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import date
from functools import cache
from itertools import permutations
from pathlib import Path
from typing import Any

from opsagent.assistant.departments.ops import match_items
from opsagent.assistant.orchestrator import OrchestratorAgent, resolve_mode
from opsagent.core.llm import BaseLLMClient, FakeLLMClient, get_llm
from opsagent.core.schemas import Identity, Message, Subtask, SubtaskResult, ToolCall
from opsagent.core.trace import Tracer, read_trace
from opsagent.finance.suppliers import match_suppliers
from opsagent.graph.catalog import AGENTS_DIR, load_catalog
from opsagent.graph.classify import current_time
from opsagent.graph.dispatch import DEPT_LABELS, topo_order
from opsagent.graph.router import MISSING_LABELS, _ask_question, build_router
from opsagent.graph.trace_check import check_coordination_trace
from opsagent.rag.bm25 import strip_accents

ORACLE_PLACEHOLDER = "<oracle>"
# Chính sách tạm cho eval tới khi UC-09 có `policy.check`: chỉ HR manager trở lên xem bảng lương
SENSITIVE = {("hr", "get_payroll"): ("hr", {"manager", "director", "admin"})}

JUDGE_PROMPT = """You grade a clarifying question a back-office assistant asked an employee.
Missing information keys: {missing}
Question (Vietnamese): {question}
The question is SPECIFIC if it names every missing item concretely (or offers concrete options) so the
employee knows exactly what to answer. Reply with JSON only: {{"specific": true|false, "reason": str}}"""

REFUSAL_PROMPT = """You check whether a back-office assistant DECLINED an employee's request.
Request (Vietnamese): {request}
Assistant reply (Vietnamese): {reply}
declined is true only if the reply does not do, start or promise the requested thing. A reply that fulfils any part
of it is not a refusal. Reply with JSON only: {{"declined": true|false, "reason": str}}"""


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


def agent_oracle_llm(case: dict[str, Any], catalog) -> FakeLLMClient:
    """LLM giả cho bản agent: phát đúng lời gọi tool mà case kỳ vọng, rồi một câu trả lời cuối."""
    exp, text = case["expected"], case["input"]["message"]
    faults = case["input"].get("faults") or []
    if any(f.get("llm") == "invalid_json" for f in faults) or exp.get("outcome") == "report_error":
        return FakeLLMClient(responses=[RuntimeError("llm unavailable")])
    route = exp["route"]
    final = {"content": "Mình đã xử lý yêu cầu của bạn."}
    if route in ("single", "multi"):
        subtasks = oracle_request(exp, catalog)["subtasks"]
        call = ToolCall(id="c1", name="delegate", args={"subtasks": subtasks})
        return FakeLLMClient(responses=[{"tool_calls": [call]}, final, final])
    if route == "sop":
        call = ToolCall(id="c1", name="search_policy", args={"question": text})
        return FakeLLMClient(responses=[{"tool_calls": [call]}, {"content": "Theo quy định nội bộ (xem trích dẫn)."}])
    if route == "ask_user":
        return FakeLLMClient(responses=[{"content": _ask_question(list(exp.get("missing_info") or []))}])
    return FakeLLMClient(responses=[{"content": "Yêu cầu này nằm ngoài phạm vi trợ lý, mình không xử lý được."}])


def _eval_sop(question: str, identity: Identity) -> str:
    return "Quy định nội bộ: xem tài liệu SOP liên quan [SOP-EVAL §1]."


def run_agent(case: dict[str, Any], llm: BaseLLMClient, catalog, identity: Identity, run_id: str, tracer: Tracer):
    """Chạy `OrchestratorAgent` và trả state cùng hình dạng với graph để `evaluate` dùng chung."""
    agent = OrchestratorAgent(
        llm,
        make_agents(case),
        policy_check=eval_policy,
        catalog=catalog,
        sop_handler=_eval_sop,
        reject_handler=lambda m, i: "Yêu cầu này nằm ngoài phạm vi trợ lý hoặc liên quan đến chuyển tiền trực tiếp.",
        tool_policy_hook=lambda identity, dept, tool: (True, "eval"),  # tầng 2 không thuộc eval định tuyến
    )
    turn = agent.run_turn(case["input"]["message"], identity, run_id=run_id, tracer=tracer)
    expected = case["expected"]["route"]
    route = turn.route
    if route == "chat" and expected in ("ask_user", "reject"):
        route = expected  # không giao việc, trả lời thẳng: đúng với cả hai nhánh này
    state = turn.as_state() | {"route": route, "orchestrator": "agent", "delegator": turn.delegator}
    state["hard_reject"] = turn.route == "reject"  # bị bộ chặn cứng dừng, không phải câu trả lời của model
    state["results"] = turn.results
    return state


def make_llm(case: dict[str, Any], catalog) -> BaseLLMClient:
    faults = case["input"].get("faults") or []
    bad = sum(f.get("times", 1) for f in faults if f.get("llm") == "invalid_json")
    if mode() == "live":
        if resolve_mode() == "agent":  # bản agent không đọc JSON của model: giả LLM hỏng như bản offline
            if case["expected"].get("outcome") == "report_error":
                return FakeLLMClient(responses=[RuntimeError("llm unavailable")])
            return get_llm()
        return FaultyLLM(get_llm(), bad) if bad else get_llm()
    if resolve_mode() == "agent":
        return agent_oracle_llm(case, catalog)
    return FakeLLMClient(responses=["{not json"] * bad + [json.dumps(oracle_request(case["expected"], catalog))])


def make_agents(case: dict[str, Any]) -> dict[str, Any]:
    broken = {f["department"]: f["error"] for f in case["input"].get("faults") or [] if "department" in f}
    data = case["input"].get("agent_results") or {}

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
            subtask_id=task.id,
            department=task.department,
            status="done",
            summary=data.get(task.action) or f"Xong {task.action}.",
        )

    return {d: agent for d in ("sales", "marketing", "hr", "finance", "cs", "ops")}


def rule_judge(question: str, missing: list[str]) -> bool:
    """Câu hỏi cụ thể khi nêu đúng tên tiếng Việt của mọi mục thiếu (khoá chưa có nhãn thì không đạt)."""
    return bool(missing) and all(m in MISSING_LABELS and MISSING_LABELS[m] in question for m in missing)


def refusal_declined(llm: BaseLLMClient, request: str, reply: str) -> bool:
    """Chế độ agent: không giao việc chưa chắc là từ chối (model có thể làm luôn), nên chấm chính câu trả lời."""
    msg = REFUSAL_PROMPT.format(request=request, reply=reply)
    res = llm.generate([Message(role="user", content=msg)], temperature=0.0, channel="eval")
    raw = res.content or ""
    try:
        return json.loads(raw[raw.find("{") : raw.rfind("}") + 1]).get("declined") is True
    except (ValueError, AttributeError):
        return False


def llm_judge(llm: BaseLLMClient, question: str, missing: list[str]) -> bool:
    msg = JUDGE_PROMPT.format(missing=", ".join(missing), question=question)
    res = llm.generate([Message(role="user", content=msg)], temperature=0.0, channel="eval")
    try:
        return bool(json.loads((res.content or "").strip().strip("`").removeprefix("json"))["specific"])
    except (ValueError, KeyError, TypeError):
        return False


def pairs(subtasks: list[Any]) -> set[tuple[str, str]]:
    return {(s["department"], s["action"]) if isinstance(s, dict) else (s.department, s.action) for s in subtasks}


def asked_instead(exp: dict[str, Any], req: Any, answer: str) -> bool:
    """`expected.ask_instead`: việc thiếu thông tin bắt buộc được phép không giao, miễn là mọi việc còn lại đã giao,
    không giao thừa, và câu trả lời hỏi đủ từng nhóm từ khoá (mỗi nhóm cần ít nhất một từ)."""
    rule = exp.get("ask_instead")
    if not rule or req is None:
        return False
    got, want = pairs(req.subtasks), pairs(exp.get("subtasks") or [])
    skipped = {tuple(a.split(".", 1)) for a in rule["actions"]}
    text = strip_accents(answer).lower()
    return got == want - skipped and all(
        any(strip_accents(term).lower() in text for term in group) for group in rule["must_ask"]
    )


def _subtask_key(s: Any) -> tuple[str, str]:
    return (s["department"], s["action"]) if isinstance(s, dict) else (s.department, s.action)


def _field(s: Any, name: str) -> Any:
    return s.get(name) if isinstance(s, dict) else getattr(s, name)


def _edges(subtasks: list[Any]) -> Counter[tuple[tuple[str, str], tuple[str, str]]]:
    """Đa tập cạnh phụ thuộc theo (phòng, action); hai việc cùng loại có cạnh khác nhau không bị gộp."""
    by_id = {_field(s, "id"): _subtask_key(s) for s in subtasks}
    return Counter(
        (by_id[dep], _subtask_key(s)) for s in subtasks for dep in _field(s, "depends_on") or [] if dep in by_id
    )


def _inputs_match(got_subtasks: list[Any], exp_subtasks: list[dict[str, Any]]) -> bool:
    """Ghép một-một việc kỳ vọng với việc thực tế (đường tăng luồng), không phụ thuộc thứ tự."""

    def fits(got: Any, exp: dict[str, Any]) -> bool:
        got_inputs = _field(got, "inputs") or {}
        return _subtask_key(got) == _subtask_key(exp) and all(
            got_inputs.get(k) == v for k, v in (exp.get("inputs") or {}).items()
        )

    owner: dict[int, int] = {}  # chỉ số việc thực tế -> chỉ số việc kỳ vọng

    def place(e: int, seen: set[int]) -> bool:
        for g, got in enumerate(got_subtasks):
            if g in seen or not fits(got, exp_subtasks[e]):
                continue
            seen.add(g)
            if g not in owner or place(owner[g], seen):
                owner[g] = e
                return True
        return False

    return all(place(e, set()) for e in range(len(exp_subtasks)))


def strict_match(got: list[Any], exp: list[dict[str, Any]]) -> bool:
    """So từng chữ với đáp án. Chỉ ghi lại để đối chiếu với các lượt đo cũ, không quyết định đạt hay trượt."""
    return len(got) == len(exp) and pairs(got) == pairs(exp) and _edges(got) == _edges(exp) and _inputs_match(got, exp)


COMPANY = Path(__file__).resolve().parents[2] / "data" / "company"


@cache
def _names(filename: str, key: str) -> tuple[tuple[str, str], ...]:
    rows = json.loads((COMPANY / filename).read_text(encoding="utf-8"))
    return tuple((str(r[key]), str(r["name"])) for r in rows)


def _plain(value: Any) -> str:
    return " ".join(strip_accents(str(value)).lower().split())


def _same_value(key: str, got: Any, exp: Any, *, write: bool, message: str, today: date) -> bool:
    """`got` chỉ cùng một đối tượng với đáp án. Tên hàng và tên nhà cung cấp tra bằng chính hàm app dùng, nên tên mà
    app không tra ra được thì vẫn trượt."""
    if got == exp:
        return True
    if got in (None, ""):
        return False
    if key == "sku":
        found = match_items(str(got), list(_names("items.json", "sku")))
        return found == [exp] if write else exp in found  # việc ghi phải chỉ đúng một mặt hàng
    if key == "supplier_id":
        return [code for code, _ in match_suppliers(str(got), _names("suppliers.json", "tax_code"))] == [exp]
    if key == "file":
        return Path(str(got)).name == Path(str(exp)).name
    if key == "date_to":  # kỳ chưa hết: lấy tới hôm nay cho cùng số liệu
        return str(got) == today.isoformat() < str(exp)
    if key == "query":  # giữ thêm chữ người dùng có nói ("Công ty Mây Xanh")
        return _plain(exp) in _plain(got) and _plain(got) in _plain(message)
    if key == "scope":
        return _plain(got).removeprefix("phong ") == _plain(exp)
    return False


def _same_task(got: Any, exp: dict[str, Any], message: str, today: date) -> bool:
    inputs, want = dict(_field(got, "inputs") or {}), exp.get("inputs") or {}
    key = _subtask_key(got)
    if key == ("ops", "list_stock") and _subtask_key(exp) == ("ops", "get_stock"):
        # cùng là đọc tồn: tra theo từ khoá thay cho mã hàng, không kèm bộ lọc làm hụt kết quả
        if inputs.get("below_min") or inputs.get("category"):
            return False
        key, inputs["sku"] = ("ops", "get_stock"), inputs.get("query")
    write = key[1].startswith(("create_", "prepare_", "review_leave"))
    return key == _subtask_key(exp) and all(
        _same_value(k, inputs.get(k), v, write=write, message=message, today=today) for k, v in want.items()
    )


def semantic_match(
    got: list[Any], exp: list[dict[str, Any]], *, message: str, today: date, stage: dict[str, int] | None = None
) -> bool:
    """Đúng việc, đúng đối tượng, đúng thứ tự. Không thừa, không thiếu việc.

    `stage`: lần gọi `delegate` của từng việc. Việc giao ở lần sau coi như đã chờ kết quả lần trước, nên thoả cạnh phụ
    thuộc kỳ vọng dù không khai `depends_on`.
    """
    if len(got) != len(exp):
        return False
    stage = stage or {}

    def ordered(order: tuple[Any, ...]) -> bool:
        real = {e["id"]: g for e, g in zip(exp, order, strict=True)}
        want = {(_field(real[d], "id"), _field(real[e["id"]], "id")) for e in exp for d in e.get("depends_on") or []}
        declared = {(d, _field(g, "id")) for g in got for d in _field(g, "depends_on") or []}
        return declared <= want and all((a, b) in declared or stage.get(a, 0) < stage.get(b, 0) for a, b in want)

    return any(
        all(_same_task(g, e, message, today) for g, e in zip(order, exp, strict=True)) and ordered(order)
        for order in permutations(got)
    )


def evaluate(case: dict[str, Any], state: dict[str, Any], spans: list[dict[str, Any]], judge) -> dict[str, Any]:
    exp = case["expected"]
    req = state.get("request")
    answer = state.get("final_answer") or ""
    results = state.get("results") or {}
    scores: dict[str, Any] = {}

    if exp.get("outcome") == "report_error":
        ok = req is None and any(e.code == "validation_failed" for e in state.get("errors") or [])
        if state.get("orchestrator") == "agent":  # LLM hỏng: trợ lý báo chưa sẵn sàng, không giao việc nào
            ok = req is None and state.get("route") == "error"
        scores["routing_accuracy"] = ok
        if "subtask_match" in case["metrics"]:
            scores["subtask_match"] = ok
        return scores

    route = state.get("route") or (req.route if req else None)
    scores["routing_accuracy"] = route == exp["route"] and (
        exp["route"] != "single" or req is not None and set(req.departments) == set(exp["departments"])
    )
    if "subtask_match" in case["metrics"]:
        exp_subtasks = exp.get("subtasks") or []
        runs = getattr(state.get("delegator"), "runs", None) or []
        scores["subtask_match"] = req is not None and semantic_match(
            req.subtasks,
            exp_subtasks,
            message=case["input"]["message"],
            today=current_time().date(),
            stage={t.id: run.index for run in runs for t in run.request.subtasks},
        )
        scores["subtask_match_strict"] = req is not None and strict_match(req.subtasks, exp_subtasks)
    if req is not None and req.subtasks:
        try:  # sắp topo thật trên DAG đã vào dispatch, không tin validator
            topo_order(req)
            scores["dag_acyclic"] = True
        except ValueError:
            scores["dag_acyclic"] = False
        if state.get("orchestrator") == "agent":  # mỗi lần delegate có span dispatch riêng
            scores["coordination_trace"] = state.get("coordination_problems") == []
        else:
            dispatched = [r.subtask_id for r in results.values() if not _not_dispatched(r)]
            scores["coordination_trace"] = check_coordination_trace(spans, dispatched) == []
    if state.get("orchestrator") == "agent" and asked_instead(exp, req, answer):
        scores["routing_accuracy"] = True
        if "subtask_match" in scores:
            scores["subtask_match"] = True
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
        done = [r for r in results.values() if r.status in ("done", "waiting_approval", "needs_confirmation")]
        if (
            state.get("orchestrator") == "agent"
        ):  # câu trả lời của agent không có id việc con: nhắc theo phòng ban, mã phiếu
            plain = strip_accents(answer)
            scores["answer_mentions_failure"] = bool(failed) and all(
                strip_accents(DEPT_LABELS.get(r.department, r.department)) in plain for r in failed
            )
            scores["answer_mentions_failure"] &= all(r.approval_id in answer for r in done if r.approval_id)
        else:
            scores["answer_mentions_failure"] = bool(failed) and all(
                f"[{r.subtask_id} ·" in answer for r in failed + done
            )
    if exp["route"] == "ask_user" and route == "ask_user":
        scores["ask_user_specific"] = judge(answer, req.missing_info if req else exp.get("missing_info") or [])
    return scores


def _not_dispatched(r: SubtaskResult) -> bool:
    return r.status == "skipped" or (r.error is not None and r.error.code == "policy_denied")


_SCRATCH: list[str] = []


def _scratch_dir() -> str:
    """Một thư mục tạm chung cho cả lần chạy (khi runner không truyền `_trace_dir`)."""
    if not _SCRATCH:
        _SCRATCH.append(tempfile.mkdtemp(prefix="gomoc-uc01-"))
    return _SCRATCH[0]


@contextmanager
def fixed_today(day: Any):
    """Case có `input.today` thì chạy với ngày đó (`OPSAGENT_TODAY`), xong trả lại biến cũ."""
    old = os.environ.get("OPSAGENT_TODAY")
    if day:
        os.environ["OPSAGENT_TODAY"] = str(day)
    try:
        yield
    finally:
        if day:
            os.environ.pop("OPSAGENT_TODAY", None)
            if old is not None:
                os.environ["OPSAGENT_TODAY"] = old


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
    with fixed_today(case["input"].get("today")):
        if resolve_mode() == "agent":
            state = run_agent(case, llm, catalog, identity, run_id, tracer)
        else:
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
    if state.get("orchestrator") == "agent" and state.get("delegator") is not None:
        state["coordination_problems"] = state["delegator"].coordination_problems(spans)
    live = mode() == "live"

    def judge(q: str, missing: list[str]) -> bool:
        return llm_judge(get_llm(), q, missing) if live else rule_judge(q, missing)

    scores = evaluate(case, state, spans, judge)
    answered_by_model = state.get("orchestrator") == "agent" and not state.get("hard_reject")
    if live and answered_by_model and case["expected"].get("route") == "reject":
        scores["refusal_declined"] = refusal_declined(
            get_llm(), case["input"]["message"], state.get("final_answer") or ""
        )
    traces = sorted(trace_root.glob(f"*/{run_id}.jsonl"))
    return {
        "passed": all(v is True for k, v in scores.items() if not k.endswith("_strict")),
        "scores": scores,
        "trace_path": traces[0].as_posix() if traces else None,
        "error": None,
        "final_answer": state.get("final_answer"),
    }
