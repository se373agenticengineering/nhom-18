"""Dispatch DAG và aggregate của route multi (UC-01 tiêu chí 3, 6; issue #26)."""

import json
import threading
import time

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, Subtask, SubtaskResult
from opsagent.graph.catalog import ActionSpec
from opsagent.graph.dispatch import aggregate_answer, plan_wave
from opsagent.graph.router import build_router

ANY = {"x": "str | None"}
CATALOG = {
    "ops": {"get_stock": ActionSpec("get_stock", ANY), "create_stock_request": ActionSpec("create_stock_request", ANY)},
    "finance": {"prepare_payment": ActionSpec("prepare_payment", ANY)},
    "hr": {"get_shift_schedule": ActionSpec("get_shift_schedule", ANY)},
    "sales": {"get_sales_summary": ActionSpec("get_sales_summary", ANY)},
}
ME = Identity(user_id="emp_001", department="ops", role="director", branch="hq", channel="eval", channel_user_id="e")


def t(id, dept, action, deps=()):
    return {"id": id, "department": dept, "action": action, "inputs": {}, "depends_on": list(deps)}


def multi(*tasks):
    return {
        "intent": "x",
        "departments": sorted({x["department"] for x in tasks}),
        "subtasks": list(tasks),
        "urgency": "normal",
        "urgency_reason": "",
        "missing_info": [],
        "route": "multi",
    }


def ok(summary="xong", **kw):
    def agent(task, identity):
        return SubtaskResult(subtask_id=task.id, department=task.department, status="done", summary=summary, **kw)

    return agent


def boom(task, identity):
    raise RuntimeError("ledger down")


def run(request, agents, **kw):
    graph = build_router(FakeLLMClient(responses=[json.dumps(request)]), agents, catalog=CATALOG, **kw)
    return graph.invoke({"run_id": "r", "identity": ME, "message": "m", "results": {}, "errors": []})


# --- lập lịch -----------------------------------------------------------------


def test_plan_wave_orders_by_dependencies():
    tasks = [Subtask(**t("a", "ops", "get_stock")), Subtask(**t("b", "ops", "create_stock_request", ["a"]))]
    _, ready = plan_wave(tasks, {})
    assert [x.id for x in ready] == ["a"]
    done = {"a": SubtaskResult(subtask_id="a", department="ops", status="done", summary="")}
    _, ready = plan_wave(tasks, done)
    assert [x.id for x in ready] == ["b"]


def test_plan_wave_propagates_skip_along_chain():
    tasks = [
        Subtask(**t("a", "ops", "get_stock")),
        Subtask(**t("b", "ops", "create_stock_request", ["a"])),
        Subtask(**t("c", "finance", "prepare_payment", ["b"])),
    ]
    failed = {"a": SubtaskResult(subtask_id="a", department="ops", status="failed", summary="")}
    skipped, ready = plan_wave(tasks, failed)
    assert set(skipped) == {"b", "c"} and ready == []
    assert all(r.status == "skipped" for r in skipped.values())


# --- chạy cả graph ----------------------------------------------------------


def test_independent_subtasks_run_in_parallel():
    barrier = threading.Barrier(3, timeout=5)

    def wait(task, identity):
        barrier.wait()  # chỉ qua được nếu cả 3 cùng chạy một lúc
        return ok()(task, identity)

    req = multi(t("t1", "sales", "get_sales_summary"), t("t2", "ops", "get_stock"), t("t3", "hr", "get_shift_schedule"))
    state = run(req, {"sales": wait, "ops": wait, "hr": wait})
    assert {r.status for r in state["results"].values()} == {"done"}
    assert "toàn bộ" in state["final_answer"]


def test_dependent_runs_after_upstream():
    order = []

    def rec(task, identity):
        order.append(task.id)
        return ok()(task, identity)

    req = multi(t("t2", "finance", "prepare_payment", ["t1"]), t("t1", "ops", "create_stock_request"))
    state = run(req, {"ops": rec, "finance": rec})
    assert order == ["t1", "t2"]
    assert state["results"]["t2"].status == "done"


def test_agent_crash_does_not_break_run():
    """Tiêu chí 6: một việc con lỗi, câu trả lời vẫn nêu đúng phần xong và phần lỗi."""
    req = multi(
        t("t1", "ops", "create_stock_request"),
        t("t2", "finance", "prepare_payment", ["t1"]),
        t("t3", "sales", "get_sales_summary"),
    )
    state = run(req, {"ops": boom, "finance": ok(), "sales": ok("Doanh thu tuần 42 triệu")})
    res = state["results"]
    assert res["t1"].status == "failed" and res["t1"].error.code == "internal"
    assert "ledger down" in res["t1"].error.message
    assert res["t2"].status == "skipped"
    assert res["t3"].status == "done"
    answer = state["final_answer"]
    assert "2/3" not in answer and "1/3" in answer
    for needle in ("Đã xong", "[t3] Kinh doanh", "Bị lỗi", "[t1] Vận hành", "Bỏ qua", "[t2] Kế toán", "t1 (failed)"):
        assert needle in answer, needle
    assert [e.code for e in state["errors"]] == ["internal"]


def test_missing_agent_and_timeout_are_isolated():
    def slow(task, identity):
        time.sleep(1)
        return ok()(task, identity)

    req = multi(t("t1", "ops", "get_stock"), t("t2", "hr", "get_shift_schedule"), t("t3", "sales", "get_sales_summary"))
    state = run(req, {"ops": slow, "sales": ok()}, subtask_timeout_s=0.2)
    res = state["results"]
    assert res["t1"].error.code == "tool_timeout"
    assert res["t2"].error.code == "internal"
    assert res["t3"].status == "done"


def test_policy_denied_per_subtask_and_dependents_skipped():
    calls = []

    def rec(task, identity):
        calls.append(task.id)
        return ok()(task, identity)

    def policy(identity, dept, action):
        return (dept != "finance", "ops staff cannot touch finance")

    req = multi(
        t("t1", "ops", "get_stock"),
        t("t2", "finance", "prepare_payment", ["t1"]),
        t("t3", "ops", "create_stock_request", ["t2"]),
    )
    state = run(req, {"ops": rec, "finance": rec}, policy_check=policy)
    res = state["results"]
    assert res["t2"].error.code == "policy_denied"
    assert res["t3"].status == "skipped"
    assert calls == ["t1"]  # không gọi agent finance, không gọi việc phụ thuộc


def test_policy_check_exception_fails_closed():
    def broken(identity, dept, action):
        raise ValueError("policy file missing")

    req = multi(t("t1", "ops", "get_stock"), t("t2", "sales", "get_sales_summary"))
    state = run(req, {"ops": ok(), "sales": ok()}, policy_check=broken)
    assert {r.error.code for r in state["results"].values()} == {"policy_denied"}


def test_waiting_approval_collected_and_blocks_dependents():
    def pay(task, identity):
        return SubtaskResult(
            subtask_id=task.id,
            department="finance",
            status="waiting_approval",
            summary="Đã tạo đề nghị thanh toán, chờ giám đốc duyệt.",
            approval_id="apv_9",
        )

    req = multi(t("t1", "finance", "prepare_payment"), t("t2", "ops", "create_stock_request", ["t1"]))
    state = run(req, {"finance": pay, "ops": ok()})
    assert state["pending_approvals"] == ["apv_9"]
    assert state["results"]["t2"].status == "skipped"
    assert "Đang chờ duyệt" in state["final_answer"]


def test_aggregate_handles_missing_result():
    tasks = [Subtask(**t("t1", "ops", "get_stock"))]
    assert "[t1]" in aggregate_answer(tasks, {})
