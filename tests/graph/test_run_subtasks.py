"""`run_subtasks`: chạy DAG ngoài LangGraph bằng đúng các node của graph (issue #238, E1a)."""

import json
from collections import Counter

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, OpsRequest, SubtaskResult
from opsagent.core.trace import Tracer, read_trace
from opsagent.graph.dispatch import fill_from_inputs, from_refs, run_subtasks
from opsagent.graph.router import allow_all, build_router
from opsagent.graph.trace_check import check_coordination_trace
from tests.graph.test_dispatch import AGENTS, CATALOG, ME, RESTOCK, WEEKLY, boom, ok

assert Identity  # ME là Identity


def spans_of(tmp_path, name):
    return read_trace(name, root=tmp_path)


def shape(spans):
    """Tên, loại, agent của span (bỏ id, thời gian) để so hai đường chạy."""
    return Counter((s["name"], s["kind"], s["agent"]) for s in spans)


def via_function(plan, agents, tmp_path, run_id="run_fn", **kw):
    req = OpsRequest.model_validate(plan)
    tracer = Tracer(run_id, root=tmp_path)
    out = run_subtasks(req, ME, agents, allow_all, tracer, run_id=run_id, resolve_inputs=False, **kw)
    return out, read_trace(run_id, root=tmp_path)


def via_graph(plan, agents, tmp_path, run_id="run_gr"):
    tracer = Tracer(run_id, root=tmp_path)
    graph = build_router(
        FakeLLMClient(responses=[json.dumps(plan)]), agents, catalog=CATALOG, tracer=tracer, policy_check=allow_all
    )
    state = graph.invoke(
        {"run_id": run_id, "identity": ME, "message": "m", "results": {}, "errors": [], "pending_approvals": []}
    )
    return state, read_trace(run_id, root=tmp_path)


def test_same_results_answer_and_spans_as_the_graph(tmp_path):
    agents = {**AGENTS, "ops": boom}
    out, fn_spans = via_function(WEEKLY, agents, tmp_path)
    state, gr_spans = via_graph(WEEKLY, agents, tmp_path)
    assert {k: v.status for k, v in out.results.items()} == {k: v.status for k, v in state["results"].items()}
    assert out.results["t2"].error.code == state["results"]["t2"].error.code
    assert out.final_answer == state["final_answer"]
    assert shape(fn_spans) == shape(gr_spans)
    assert check_coordination_trace(fn_spans, out.delivered) == []
    assert out.delivered == ["t1", "t2", "t3"]


def test_dependency_skip_and_approval_collection_match_the_graph(tmp_path):
    out, spans = via_function(RESTOCK, AGENTS, tmp_path)
    state, gr_spans = via_graph(RESTOCK, AGENTS, tmp_path)
    assert out.final_answer == state["final_answer"]
    assert out.pending_approvals == state["pending_approvals"] == ["apv_001"]
    failing = {**AGENTS, "ops": boom}
    out2, _ = via_function(RESTOCK, failing, tmp_path, run_id="run_fn2")
    assert out2.results["t2"].status == "skipped"
    assert out2.delivered == ["t1"]


def test_no_new_work_after_run_timeout(tmp_path):
    out, spans = via_function(RESTOCK, AGENTS, tmp_path, run_timeout_s=-1)
    assert out.results["t1"].status == "skipped"  # như graph: việc phụ thuộc không được ghi riêng
    assert "3 phút" in out.results["t1"].summary
    assert out.delivered == []


def test_policy_denial_and_policy_error_fail_closed(tmp_path):
    def deny_sales(identity, dept, action):
        if dept == "hr":
            raise RuntimeError("policy store down")
        return dept != "sales", "no sales"

    req = OpsRequest.model_validate(WEEKLY)
    out = run_subtasks(req, ME, AGENTS, deny_sales, None, run_id="run_p", resolve_inputs=False)
    assert out.results["t1"].error.code == "policy_denied"
    assert out.results["t3"].error.code == "policy_denied" and "policy check error" in out.results["t3"].error.message
    assert out.results["t2"].status == "done"
    assert out.delivered == ["t2"]


def test_handler_run_id_defaults_to_run_id_and_can_differ(tmp_path):
    from opsagent.graph.dispatch import current_run_id

    seen = []

    def agent(task, identity):
        seen.append(current_run_id())
        return SubtaskResult(subtask_id=task.id, department=task.department, status="done", summary="ok")

    req = OpsRequest.model_validate(WEEKLY)
    run_subtasks(req, ME, {"sales": agent, "ops": agent, "hr": agent}, allow_all, None, run_id="run_a")
    run_subtasks(
        req, ME, {"sales": agent, "ops": agent, "hr": agent}, allow_all, None, run_id="run_a", handler_run_id="run_a-d2"
    )
    assert seen == ["run_a"] * 3 + ["run_a-d2"] * 3


def test_router_graph_does_not_fill_from_references():
    """Hành vi của router giữ nguyên: `from:<id>` đi nguyên văn tới agent (chỉ đường `delegate` mới điền)."""
    plan = {
        **RESTOCK,
        "subtasks": [
            RESTOCK["subtasks"][0],
            {**RESTOCK["subtasks"][1], "inputs": {"supplier_id": "from:t1"}},
        ],
    }
    seen = []

    def finance(task, identity):
        seen.append(task.inputs)
        return SubtaskResult(subtask_id=task.id, department="finance", status="done", summary="ok")

    graph = build_router(
        FakeLLMClient(responses=[json.dumps(plan)]),
        {**AGENTS, "ops": ok("x"), "finance": finance},
        catalog=CATALOG,
        policy_check=allow_all,
    )
    graph.invoke(
        {"run_id": "run_x", "identity": ME, "message": "m", "results": {}, "errors": [], "pending_approvals": []}
    )
    assert seen == [{"supplier_id": "from:t1"}]


def test_from_refs_and_fill_helper():
    assert from_refs("from:t1") == ["t1"] and from_refs("from:t1, t2") == ["t1", "t2"]
    assert from_refs("hello") is None and from_refs(5) is None and from_refs("From:t1") is None
    from opsagent.core.schemas import Subtask

    task = Subtask(
        id="t3",
        department="finance",
        action="prepare_payment",
        inputs={"supplier_id": "from:t1,t2"},
        depends_on=["t1", "t2"],
    )
    up = {
        "t1": SubtaskResult(
            subtask_id="t1", department="ops", status="done", summary="", output={"supplier_id": {"a": 1}}
        ),
        "t2": SubtaskResult(subtask_id="t2", department="ops", status="done", summary="", output={"supplier_id": "S2"}),
    }
    filled, why = fill_from_inputs(task, up)  # t1 không phải giá trị thô, lấy t2
    assert why is None and filled.inputs == {"supplier_id": "S2"} and task.inputs == {"supplier_id": "from:t1,t2"}
    _, why = fill_from_inputs(task, {"t1": up["t1"]})
    assert why is not None and "t2 is not a finished dependency" in why
    plain = Subtask(id="t4", department="ops", action="list_below_min", inputs={"branch": "hq"})
    assert fill_from_inputs(plain, {})[0] is plain
