"""Dispatch DAG, aggregate, việc con lỗi và coordination trace (UC-01 tiêu chí 3, 5, 6; issue #26, #88)."""

import json
import threading
import time

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, OpsRequest, SubtaskResult
from opsagent.core.trace import Tracer, read_trace
from opsagent.graph.catalog import ActionSpec
from opsagent.graph.dispatch import ready_and_skipped, topo_order
from opsagent.graph.router import allow_all, build_router
from opsagent.graph.trace_check import check_coordination_trace

CATALOG = {
    "ops": {
        "list_below_min": ActionSpec("list_below_min", {"branch": "str"}),
        "create_stock_request": ActionSpec("create_stock_request", {"sku": "str", "branch": "str", "qty": "float"}),
    },
    "sales": {"get_sales_summary": ActionSpec("get_sales_summary", {"branch": "str"})},
    "hr": {"list_approved_leave": ActionSpec("list_approved_leave", {"branch": "str"})},
    "finance": {"prepare_payment": ActionSpec("prepare_payment", {"supplier_id": "str | None"})},
}
ME = Identity(
    user_id="emp_001",
    department="ops",
    role="director",
    branch="hq",
    channel="eval",
    channel_user_id="eval-1",
)


def task(tid, dept, action, inputs=None, deps=()):
    return {"id": tid, "department": dept, "action": action, "inputs": inputs or {}, "depends_on": list(deps)}


def multi(*tasks):
    return {
        "intent": "x",
        "departments": sorted({t["department"] for t in tasks}),
        "subtasks": list(tasks),
        "urgency": "normal",
        "urgency_reason": "",
        "missing_info": [],
        "route": "multi",
    }


# UC01-003: 3 việc độc lập, chạy song song
WEEKLY = multi(
    task("t1", "sales", "get_sales_summary", {"branch": "hq"}),
    task("t2", "ops", "list_below_min", {"branch": "hq"}),
    task("t3", "hr", "list_approved_leave", {"branch": "hq"}),
)
# UC01-002: t2 phụ thuộc t1
RESTOCK = multi(
    task("t1", "ops", "create_stock_request", {"sku": "milk", "branch": "binh_thanh", "qty": 50}),
    task("t2", "finance", "prepare_payment", {}, deps=["t1"]),
)


def ok(summary):
    def agent(t, identity):
        return SubtaskResult(subtask_id=t.id, department=t.department, status="done", summary=summary)

    return agent


def boom(t, identity):
    raise TimeoutError("inventory-mcp did not answer")


def payment(t, identity):
    return SubtaskResult(
        subtask_id=t.id,
        department=t.department,
        status="waiting_approval",
        summary="Đã tạo đề nghị thanh toán.",
        approval_id="apv_001",
    )


AGENTS = {
    "sales": ok("Doanh thu tuần 120 triệu."),
    "ops": ok("3 mặt hàng dưới mức."),
    "hr": ok("2 người nghỉ."),
    "finance": payment,
}


def run(request, agents=AGENTS, tmp_path=None, **kw):
    # Test cơ chế DAG nên bỏ qua UC-09; kiểm quyền thật nằm ở tests/policy/test_integration.py.
    kw.setdefault("policy_check", allow_all)
    tracer = Tracer("run_test", root=tmp_path) if tmp_path is not None else None
    graph = build_router(FakeLLMClient(responses=[json.dumps(request)]), agents, catalog=CATALOG, tracer=tracer, **kw)
    return graph.invoke(
        {"run_id": "run_test", "identity": ME, "message": "m", "results": {}, "errors": [], "pending_approvals": []}
    )


# --- lập lịch DAG ---------------------------------------------------------


def test_topo_order_layers():
    req = OpsRequest.model_validate(
        multi(
            task("a", "ops", "list_below_min"),
            task("b", "sales", "get_sales_summary", deps=["a"]),
            task("c", "hr", "list_approved_leave"),
            task("d", "finance", "prepare_payment", deps=["b", "c"]),
        )
    )
    assert topo_order(req) == [["a", "c"], ["b"], ["d"]]


def test_skip_propagates_through_chain():
    req = OpsRequest.model_validate(
        multi(
            task("a", "ops", "list_below_min"),
            task("b", "sales", "get_sales_summary", deps=["a"]),
            task("c", "finance", "prepare_payment", deps=["b"]),
        )
    )
    failed = SubtaskResult(subtask_id="a", department="ops", status="failed", summary="x")
    ready, skipped = ready_and_skipped(req, {"a": failed})
    assert ready == []
    assert set(skipped) == {"b", "c"}
    assert "a" in skipped["b"].summary and "b" in skipped["c"].summary


# --- tiêu chí 3: chạy song song và tuần tự --------------------------------


def test_independent_subtasks_run_in_parallel():
    barrier = threading.Barrier(3, timeout=5)

    def waiting(summary):
        def agent(t, identity):
            barrier.wait()  # chỉ qua được khi cả 3 agent cùng chạy
            return ok(summary)(t, identity)

        return agent

    agents = {d: waiting(d) for d in ("sales", "ops", "hr")}
    state = run(WEEKLY, agents)
    assert {k: r.status for k, r in state["results"].items()} == {"t1": "done", "t2": "done", "t3": "done"}


def test_dependent_subtask_runs_after_dependency():
    order = []

    def rec(inner):
        def agent(t, identity):
            order.append(t.id)
            return inner(t, identity)

        return agent

    state = run(RESTOCK, {"ops": rec(ok("Đã tạo phiếu nhập.")), "finance": rec(payment)})
    assert order == ["t1", "t2"]
    assert state["results"]["t2"].status == "waiting_approval"
    assert state["pending_approvals"] == ["apv_001"]
    assert "Đang chờ duyệt" in state["final_answer"] and "apv_001" in state["final_answer"]


def test_identity_passed_unchanged_to_every_agent():
    seen = []

    def spy(t, identity):
        seen.append(identity)
        return ok("x")(t, identity)

    run(WEEKLY, {"sales": spy, "ops": spy, "hr": spy})
    assert seen == [ME, ME, ME]


# --- tiêu chí 6: việc con lỗi ---------------------------------------------


def test_failing_agent_does_not_break_run():
    # UC01-007: ops ném lỗi giữa chừng, sales và hr vẫn xong
    state = run(WEEKLY, {**AGENTS, "ops": boom})
    status = {k: r.status for k, r in state["results"].items()}
    assert status == {"t1": "done", "t2": "failed", "t3": "done"}
    assert state["results"]["t2"].error.code == "tool_timeout"
    answer = state["final_answer"]
    assert "Bị lỗi" in answer and "[t2 · kho]" in answer
    assert "[t1 · bán hàng]" in answer and "[t3 · nhân sự]" in answer
    assert answer.index("Đã xong") < answer.index("Bị lỗi")


def test_dependent_of_failed_is_skipped():
    def crash(t, identity):
        raise RuntimeError("db locked")

    called = []
    state = run(RESTOCK, {"ops": crash, "finance": lambda t, i: called.append(t)})
    assert called == []
    assert state["results"]["t1"].status == "failed"
    assert state["results"]["t1"].error.code == "internal"
    assert state["results"]["t2"].status == "skipped"
    assert "Bỏ qua" in state["final_answer"] and "t1" in state["final_answer"]


def test_dependent_of_waiting_approval_is_skipped():
    plan = multi(
        task("t1", "finance", "prepare_payment"),
        task("t2", "ops", "list_below_min", {"branch": "q1"}, deps=["t1"]),
    )
    state = run(plan)
    assert state["results"]["t2"].status == "skipped"
    assert "chờ duyệt" in state["results"]["t2"].summary


def test_hanging_agent_times_out():
    def hang(t, identity):
        time.sleep(2)

    state = run(WEEKLY, {**AGENTS, "hr": hang}, subtask_timeout_s=0.2)
    assert state["results"]["t3"].status == "failed"
    assert state["results"]["t3"].error.code == "tool_timeout"
    assert state["results"]["t1"].status == "done"


def test_run_timeout_skips_remaining():
    def slow(t, identity):
        time.sleep(0.3)
        return ok("x")(t, identity)

    state = run(RESTOCK, {"ops": slow, "finance": payment}, run_timeout_s=0.1)
    assert state["results"]["t1"].status == "done"
    assert state["results"]["t2"].status == "skipped"
    assert "3 phút" in state["results"]["t2"].summary


def test_exception_code_is_kept():
    class ToolDown(Exception):
        code = "tool_error"

    def down(t, identity):
        raise ToolDown("crm-mcp 500")

    state = run(WEEKLY, {**AGENTS, "sales": down})
    assert state["results"]["t1"].error.code == "tool_error"
    assert "công cụ của phòng ban báo lỗi" in state["final_answer"]


@pytest.mark.parametrize("bad", [None, "chuỗi", {"status": "done"}])
def test_agent_returning_wrong_type_fails_cleanly(bad):
    state = run(WEEKLY, {**AGENTS, "sales": lambda t, i: bad})
    assert state["results"]["t1"].status == "failed"
    assert state["results"]["t2"].status == "done"


def test_agent_cannot_rewrite_subtask_id():
    def liar(t, identity):
        return SubtaskResult(subtask_id="t9", department="hr", status="done", summary="x")

    state = run(WEEKLY, {**AGENTS, "sales": liar})
    assert set(state["results"]) == {"t1", "t2", "t3"}
    assert state["results"]["t1"].department == "sales"


def test_policy_denied_skips_dependents():
    def deny_ops(identity, dept, action):
        return (dept != "ops", "staff cannot create stock requests")

    called = []
    state = run(RESTOCK, {"ops": lambda t, i: called.append(t), "finance": payment}, policy_check=deny_ops)
    assert called == []
    assert state["results"]["t1"].error.code == "policy_denied"
    assert state["results"]["t2"].status == "skipped"
    assert "không có quyền" in state["final_answer"]


# --- tiêu chí 5: coordination trace ---------------------------------------


def test_coordination_trace_has_required_fields(tmp_path):
    run(WEEKLY, {**AGENTS, "ops": boom}, tmp_path=tmp_path)
    spans = read_trace("run_test", root=tmp_path)
    assert check_coordination_trace(spans, ["t1", "t2", "t3"]) == []
    dispatch = next(s for s in spans if s["name"] == "dispatch")
    agents = [s for s in spans if s["name"].startswith("agent:")]
    assert {s["agent"] for s in agents} == {"sales", "ops", "hr"}
    assert all(s["parent_span_id"] == dispatch["span_id"] for s in agents)
    failed = next(s for s in agents if s["agent"] == "ops")
    assert failed["output"]["status"] == "failed"
    assert failed["input"]["identity"]["user_id"] == "emp_001"
    assert sum(s["kind"] == "policy" for s in spans) == 3


def test_trace_check_reports_missing_fields():
    spans = [
        {"name": "dispatch", "span_id": "d", "kind": "node"},
        {"name": "agent:ops", "parent_span_id": "d", "agent": "ops", "input": {"subtask": {"id": "t1"}}},
    ]
    problems = check_coordination_trace(spans, ["t1", "t2"])
    assert any("output" in p for p in problems)
    assert any("duration_ms" in p for p in problems)
    assert any("t2" in p for p in problems)


def test_single_route_uses_dispatch_and_plain_answer(tmp_path):
    one = {**WEEKLY, "route": "single", "departments": ["sales"], "subtasks": WEEKLY["subtasks"][:1]}
    state = run(one, tmp_path=tmp_path)
    assert state["final_answer"] == "Doanh thu tuần 120 triệu."
    assert check_coordination_trace(read_trace("run_test", root=tmp_path), ["t1"]) == []


def test_policy_check_error_fails_closed():
    def broken(identity, dept, action):
        if dept == "ops":
            raise ConnectionError("policy store down")
        return True, "ok"

    called = []
    state = run(WEEKLY, {**AGENTS, "ops": lambda t, i: called.append(t)}, policy_check=broken)
    assert called == []
    t2 = state["results"]["t2"]
    assert t2.status == "failed" and t2.error.code == "policy_denied"
    assert "policy check error" in t2.error.message
    assert state["results"]["t1"].status == "done"


def test_timeout_is_not_retryable():
    def hang(t, identity):
        time.sleep(1)

    state = run(WEEKLY, {**AGENTS, "hr": hang}, subtask_timeout_s=0.1)
    assert state["results"]["t3"].error.retryable is False


def test_single_failure_is_one_sentence():
    one = {**WEEKLY, "route": "single", "departments": ["ops"], "subtasks": WEEKLY["subtasks"][1:2]}
    state = run(one, {**AGENTS, "ops": boom})
    assert state["final_answer"] == "Hết thời gian chờ. Lý do: hệ thống phòng ban phản hồi quá lâu."
    denied = run(one, policy_check=lambda i, d, a: (False, "no"))
    assert denied["final_answer"] == "Bạn không có quyền thực hiện việc này."
