import json

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, OpsRequest, SubtaskResult
from opsagent.graph.catalog import ActionSpec, load_catalog
from opsagent.graph.router import build_router
from opsagent.graph.validate import validate_request

CATALOG = {
    "ops": {
        "get_stock": ActionSpec("get_stock", {"sku": "str", "branch": "str"}),
        "create_stock_request": ActionSpec(
            "create_stock_request",
            {
                "sku": "str",
                "branch": "str",
                "qty": "float",
                "supplier_id": "str | None",
            },
        ),
    },
    "hr": {"list_approved_leave": ActionSpec("list_approved_leave", {"date_range": "str"})},
}

ME = Identity(
    user_id="emp_012",
    department="ops",
    role="staff",
    branch="q1",
    channel="eval",
    channel_user_id="eval-1",
)


def req(**kw) -> dict:
    base = {
        "intent": "x",
        "departments": [],
        "subtasks": [],
        "urgency": "normal",
        "urgency_reason": "",
        "missing_info": [],
        "route": "reject",
    }
    base.update(kw)
    return base


STOCK = req(
    intent="check stock",
    departments=["ops"],
    route="single",
    subtasks=[
        {
            "id": "t1",
            "department": "ops",
            "action": "get_stock",
            "inputs": {"sku": "milk_fresh", "branch": "q1"},
        }
    ],
)
BAD_ACTION = req(
    departments=["ops"],
    route="single",
    subtasks=[{"id": "t1", "department": "ops", "action": "get_stocks", "inputs": {}}],
)


def stock_agent(task, identity):
    return SubtaskResult(
        subtask_id=task.id,
        department=task.department,
        status="done",
        summary="Còn 12 lít sữa.",
    )


def run(responses, **kw):
    llm = FakeLLMClient(responses=[json.dumps(r) if isinstance(r, dict) else r for r in responses])
    graph = build_router(llm, {"ops": stock_agent}, catalog=CATALOG, **kw)
    state = graph.invoke(
        {
            "run_id": "r1",
            "identity": ME,
            "message": "kho q1 còn bao nhiêu sữa",
            "results": {},
            "errors": [],
        }
    )
    return state, llm


# --- catalog ---------------------------------------------------------------


def test_load_catalog_skips_orchestrator_and_marks_optional(tmp_path):
    for dept, body in {
        "orchestrator": "department: orchestrator\nactions:\n  - name: noop\n",
        "ops": "department: ops\nactions:\n  - name: create_stock_request\n"
        "    inputs: {sku: str, supplier_id: str | None}\n",
        "cs": "department: cs\nactions: []\n",
    }.items():
        (tmp_path / dept).mkdir()
        (tmp_path / dept / "agent.yaml").write_text(body, encoding="utf-8")
    cat = load_catalog(tmp_path)
    assert set(cat) == {"ops"}
    assert cat["ops"]["create_stock_request"].required_inputs == {"sku"}


def test_repo_catalog_loads():
    load_catalog()


# --- validate --------------------------------------------------------------


def check(d: dict) -> list[str]:
    return validate_request(OpsRequest.model_validate(d), CATALOG)


def test_validate_ok():
    assert check(STOCK) == []


def test_validate_unknown_action_lists_allowed():
    errs = check(BAD_ACTION)
    assert len(errs) == 1 and "get_stock" in errs[0]


def test_validate_missing_and_unknown_inputs():
    d = req(
        departments=["ops"],
        route="single",
        subtasks=[
            {
                "id": "t1",
                "department": "ops",
                "action": "get_stock",
                "inputs": {"branch": "q1", "qty": 1},
            }
        ],
    )
    errs = check(d)
    assert any("missing inputs ['sku']" in e for e in errs)
    assert any("unknown inputs ['qty']" in e for e in errs)


def test_validate_optional_input_may_be_omitted():
    d = req(
        departments=["ops"],
        route="single",
        subtasks=[
            {
                "id": "t1",
                "department": "ops",
                "action": "create_stock_request",
                "inputs": {"sku": "milk_fresh", "branch": "q1", "qty": 50},
            }
        ],
    )
    assert check(d) == []


def test_validate_multi_needs_two_and_departments_match():
    one = {
        "id": "t1",
        "department": "ops",
        "action": "get_stock",
        "inputs": {"sku": "a", "branch": "q1"},
    }
    errs = check(req(departments=["ops", "hr"], route="multi", subtasks=[one]))
    assert any("at least 2" in e for e in errs)
    assert any("departments" in e for e in errs)


def test_validate_max_subtasks():
    tasks = [
        {
            "id": f"t{i}",
            "department": "ops",
            "action": "get_stock",
            "inputs": {"sku": "a", "branch": "q1"},
        }
        for i in range(7)
    ]
    assert any("at most 6" in e for e in check(req(departments=["ops"], route="multi", subtasks=tasks)))


def test_validate_reject_without_subtasks():
    task = {
        "id": "t1",
        "department": "ops",
        "action": "get_stock",
        "inputs": {"sku": "a", "branch": "q1"},
    }
    assert any("must not have subtasks" in e for e in check(req(departments=["ops"], subtasks=[task])))


# --- vòng tự sửa (tiêu chí 1 của UC-01) ------------------------------------


def test_classify_retry_once_then_ok():
    state, llm = run([BAD_ACTION, STOCK])
    assert len(llm.calls) == 2
    assert state["llm_retries"] == 1
    assert state["final_answer"] == "Còn 12 lít sữa."
    # lượt sửa có đưa lỗi của validate cho model
    assert "unknown action 'get_stocks'" in llm.calls[1]["messages"][-1].content


def test_classify_retry_three_times_reports_error():
    state, llm = run([BAD_ACTION, BAD_ACTION, BAD_ACTION, STOCK])
    assert len(llm.calls) == 3
    assert state["request"] is None
    assert state["errors"][-1].code == "validation_failed"
    assert "diễn đạt lại" in state["final_answer"]


def test_invalid_json_counts_as_correction():
    state, llm = run(["not json", STOCK])
    assert len(llm.calls) == 2
    assert state["results"]["t1"].status == "done"


def test_schema_rule_violation_is_corrected():
    # ask_user mà không có missing_info: Pydantic từ chối, model được sửa
    state, llm = run([req(route="ask_user"), req(route="ask_user", missing_info=["supplier"])])
    assert len(llm.calls) == 2
    assert "nhà cung cấp" in state["final_answer"]


def test_llm_failure_is_not_retried():
    state, llm = run([TimeoutError("slow")])
    assert len(llm.calls) == 1
    assert state["errors"][-1].code == "tool_timeout"
    assert "sự cố" in state["final_answer"]


# --- định tuyến ------------------------------------------------------------


def test_ask_user_names_missing_items():
    state, _ = run([req(route="ask_user", missing_info=["supplier", "quantity", "pickup_slot"])])
    assert "nhà cung cấp" in state["final_answer"]
    assert "số lượng" in state["final_answer"]
    assert "pickup slot" in state["final_answer"]
    assert state["results"] == {}


def test_reject_does_not_call_agents():
    called = []
    llm = FakeLLMClient(responses=[json.dumps(req(route="reject"))])
    graph = build_router(llm, {"ops": lambda t, i: called.append(t)}, catalog=CATALOG)
    state = graph.invoke(
        {
            "run_id": "r",
            "identity": ME,
            "message": "chuyển 5 triệu cho NCC",
            "results": {},
            "errors": [],
        }
    )
    assert called == []
    assert "ngoài phạm vi" in state["final_answer"]


def test_sop_goes_to_handler():
    state, _ = run([req(route="sop")], sop_handler=lambda m, i: "Theo QĐ-HR-02 §3.1 ...")
    assert state["final_answer"].startswith("Theo QĐ-HR-02")


def test_policy_denied_marks_subtask_failed():
    state, _ = run([STOCK], policy_check=lambda i, d, a: (False, "ops staff cannot read q3"))
    res = state["results"]["t1"]
    assert res.status == "failed"
    assert res.error.code == "policy_denied"


@pytest.mark.parametrize("dept", ["hr"])
def test_missing_agent_fails_cleanly(dept):
    one = req(
        departments=[dept],
        route="single",
        subtasks=[
            {
                "id": "t1",
                "department": dept,
                "action": "list_approved_leave",
                "inputs": {"date_range": "w45"},
            }
        ],
    )
    state, _ = run([one])
    assert state["results"]["t1"].error.code == "internal"


def test_validate_defaultable_and_upstream_inputs_may_be_omitted():
    """Chi nhánh/kỳ do agent tự suy ra; input của việc phụ thuộc lấy từ việc trước."""
    no_branch = {"id": "t1", "department": "ops", "action": "get_stock", "inputs": {"sku": "a"}}
    assert check(req(departments=["ops"], route="single", subtasks=[no_branch])) == []
    order = {"id": "t2", "department": "ops", "action": "create_stock_request", "inputs": {}, "depends_on": ["t1"]}
    assert check(req(departments=["ops"], route="multi", subtasks=[no_branch, order])) == []


def test_ask_user_with_subtasks_is_normalized_not_retried():
    task = {"id": "t1", "department": "ops", "action": "get_stock", "inputs": {"sku": "a"}}
    asked = req(departments=["ops"], subtasks=[task], route="ask_user", missing_info=["quantity"])
    state, llm = run([asked])
    assert len(llm.calls) == 1
    assert state["request"].subtasks == [] and state["request"].departments == []
    assert "số lượng" in state["final_answer"]


def test_prompt_lists_seed_codes_and_disables_thinking_for_qwen3():
    from opsagent.graph.classify import build_messages

    sys_msg = build_messages("x", ME, CATALOG, [], model="qwen3:8b")[0].content
    assert "milk_dongxanh_1l=" in sys_msg and "0000000001=" in sys_msg and "q3=" in sys_msg
    assert sys_msg.endswith("/no_think")
    assert not build_messages("x", ME, CATALOG, [], model="gemini-3.8-flash")[0].content.endswith("/no_think")
