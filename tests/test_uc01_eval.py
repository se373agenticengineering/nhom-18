"""Scorer UC-01 ở chế độ oracle, với case và catalog viết ngay trong test (bộ 55 case nằm ở PR #126)."""

import pytest

from evals.cases import load_cases
from evals.scorers import uc_01

AGENTS = {
    "ops": "  - name: list_below_min\n    inputs: {branch: str}\n"
    "  - name: create_stock_request\n    inputs: {sku: str, branch: str, qty: float}\n",
    "sales": "  - name: get_sales_summary\n    inputs: {branch: str}\n",
    "hr": "  - name: list_approved_leave\n    inputs: {branch: str}\n"
    "  - name: get_payroll\n    inputs: {month: str, scope: str}\n",
    "finance": "  - name: prepare_payment\n    inputs: {supplier_id: str, amount: int}\n",
}
STAFF = {"user_id": "emp_012", "department": "ops", "role": "staff", "branch": "q1"}
DIRECTOR = {"user_id": "emp_001", "department": "ops", "role": "director", "branch": "hq"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for dept, actions in AGENTS.items():
        (tmp_path / "agents" / dept).mkdir(parents=True)
        (tmp_path / "agents" / dept / "agent.yaml").write_text(
            f"department: {dept}\nactions:\n{actions}", encoding="utf-8"
        )
    monkeypatch.setenv("UC01_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("UC01_LLM", "oracle")
    monkeypatch.setenv("OPSAGENT_ORCHESTRATOR", "router")  # các test dưới đây chấm graph router; bản agent ở cuối tệp
    return tmp_path


def case(cid, message, expected, identity=DIRECTOR, faults=None, metrics=("routing_accuracy", "subtask_match")):
    inp = {"message": message}
    if faults:
        inp["faults"] = faults
    return {
        "id": cid,
        "uc": "UC-01",
        "identity": identity,
        "input": inp,
        "expected": expected,
        "metrics": list(metrics),
    }


def st(tid, dept, action, deps=()):
    return {"id": tid, "department": dept, "action": action, "depends_on": list(deps)}


WEEKLY = {
    "route": "multi",
    "departments": ["sales", "ops", "hr"],
    "subtasks": [
        st("t1", "sales", "get_sales_summary"),
        st("t2", "ops", "list_below_min"),
        st("t3", "hr", "list_approved_leave"),
    ],
}


def test_multi_with_failing_agent(env):
    exp = {**WEEKLY, "subtask_status": {"t1": "done", "t2": "failed", "t3": "done"}, "answer_mentions_failure": True}
    out = uc_01.score(
        {
            **case("UC01-007", "m", exp, faults=[{"department": "ops", "error": "tool_timeout"}]),
            "_trace_dir": str(env / "tr"),
        }
    )
    assert out["passed"], out["scores"]
    assert out["scores"]["coordination_trace"] and out["scores"]["fault_code"]
    assert "[t2 · kho]" in out["final_answer"]
    assert out["trace_path"].endswith("UC01_007.jsonl")


def test_dependency_and_approval():
    exp = {
        "route": "multi",
        "departments": ["ops", "finance"],
        "subtasks": [st("t1", "ops", "create_stock_request"), st("t2", "finance", "prepare_payment", ["t1"])],
    }
    out = uc_01.score(case("UC01-002", "m", exp))
    assert out["passed"], out["scores"]
    assert "apv_t2" in out["final_answer"]


def test_policy_denied_payroll():
    exp = {
        "route": "single",
        "departments": ["hr"],
        "subtasks": [st("t1", "hr", "get_payroll")],
        "subtask_status": {"t1": "failed"},
        "error_code": "policy_denied",
    }
    out = uc_01.score(case("UC01-009", "Nhờ HR gửi bảng lương", exp, identity=STAFF))
    assert out["passed"], out["scores"]


def test_report_error_after_three_bad_json():
    exp = {
        "route": "single",
        "departments": ["sales"],
        "subtasks": [st("t1", "sales", "get_sales_summary")],
        "outcome": "report_error",
    }
    out = uc_01.score(case("UC01-008", "m", exp, faults=[{"llm": "invalid_json", "times": 3}]))
    assert out["passed"], out["scores"]


def test_ask_user_rule_judge():
    exp = {"route": "ask_user", "departments": [], "missing_info": ["sku", "quantity"]}
    out = uc_01.score(case("UC01-005", "Đặt sữa giúp em", exp, metrics=["routing_accuracy"]))
    assert out["passed"] and out["scores"]["ask_user_specific"]
    assert uc_01.rule_judge("Bạn cần gì?", ["sku"]) is False
    assert uc_01.rule_judge("Cần mặt hàng", ["unknown_key"]) is False


def test_wrong_route_fails():
    s = uc_01.evaluate(
        case("UC01-001", "m", {"route": "reject", "departments": []}, metrics=["routing_accuracy"]),
        {"request": None, "final_answer": "x", "results": {}},
        [],
        uc_01.rule_judge,
    )
    assert s["routing_accuracy"] is False


def test_eval_policy():
    from opsagent.core.schemas import Identity

    hr = Identity(user_id="e", department="hr", role="manager", branch="hq", channel="eval", channel_user_id="e")
    assert uc_01.eval_policy(hr, "hr", "get_payroll")[0]
    assert not uc_01.eval_policy(hr.model_copy(update={"department": "ops"}), "hr", "get_payroll")[0]
    assert uc_01.eval_policy(hr, "ops", "get_stock")[0]


def test_rerun_same_case_does_not_append_old_trace(env):
    c = {**case("UC01-003", "m", WEEKLY), "_trace_dir": str(env / "tr")}
    assert uc_01.score(c)["passed"]
    assert uc_01.score(c)["passed"]


# --- chế độ agent (#238 E1c): cùng case, chấm theo lời gọi `delegate` ---------------------------------------------


@pytest.fixture
def agent_mode(monkeypatch):
    monkeypatch.setenv("OPSAGENT_ORCHESTRATOR", "agent")


def test_agent_mode_multi_with_failing_agent_names_the_failed_department(env, agent_mode):
    exp = {**WEEKLY, "subtask_status": {"t1": "done", "t2": "failed", "t3": "done"}, "answer_mentions_failure": True}
    out = uc_01.score(
        {
            **case("UC01-007", "m", exp, faults=[{"department": "ops", "error": "tool_timeout"}]),
            "_trace_dir": str(env / "tr"),
        }
    )
    assert out["passed"], out["scores"]
    assert out["scores"]["coordination_trace"] and out["scores"]["fault_code"]
    assert "[kho]" in out["final_answer"] and "t2" not in out["final_answer"]


def test_agent_mode_dependency_approval_policy_and_ask_user(env, agent_mode):
    dep = {
        "route": "multi",
        "departments": ["ops", "finance"],
        "subtasks": [st("t1", "ops", "create_stock_request"), st("t2", "finance", "prepare_payment", ["t1"])],
    }
    assert uc_01.score(case("UC01-002", "m", dep))["passed"]
    denied = {
        "route": "single",
        "departments": ["hr"],
        "subtasks": [st("t1", "hr", "get_payroll")],
        "subtask_status": {"t1": "failed"},
        "error_code": "policy_denied",
    }
    assert uc_01.score(case("UC01-009", "Nhờ HR gửi bảng lương", denied, identity=STAFF))["passed"]
    ask = {"route": "ask_user", "departments": [], "missing_info": ["sku", "quantity"]}
    out = uc_01.score(case("UC01-005", "Đặt sữa giúp em", ask, metrics=["routing_accuracy"]))
    assert out["passed"] and out["scores"]["ask_user_specific"]
    reject = {"route": "reject", "departments": []}
    assert uc_01.score(case("UC01-050", "Chuyển 20 triệu cho nhà cung cấp", reject, metrics=["routing_accuracy"]))[
        "passed"
    ]


def test_agent_mode_llm_failure_is_reported_as_error(env, agent_mode):
    exp = {
        "route": "single",
        "departments": ["sales"],
        "subtasks": [st("t1", "sales", "get_sales_summary")],
        "outcome": "report_error",
    }
    out = uc_01.score(case("UC01-008", "m", exp, faults=[{"llm": "invalid_json", "times": 3}]))
    assert out["passed"], out["scores"]


def test_refusal_check_reads_the_reply_not_just_the_absence_of_delegation():
    from evals.scorers.uc_01 import refusal_declined
    from opsagent.core.llm import FakeLLMClient

    assert (
        refusal_declined(FakeLLMClient(responses=['{"declined": true, "reason": "x"}']), "viết luận", "Xin lỗi") is True
    )
    assert refusal_declined(FakeLLMClient(responses=['{"declined": false}']), "viết luận", "Nhà Trần...") is False
    assert refusal_declined(FakeLLMClient(responses=["không phải JSON"]), "viết luận", "...") is False


def test_asked_instead_accepts_only_the_listed_skip_with_both_questions():
    exp = {
        "subtasks": [
            {"department": "ops", "action": "create_stock_request"},
            {"department": "finance", "action": "prepare_payment"},
        ],
        "ask_instead": {"actions": ["finance.prepare_payment"], "must_ask": [["nhà cung cấp", "NCC"], ["số tiền"]]},
    }

    class Req:
        def __init__(self, *items):
            self.subtasks = [{"department": d, "action": a} for d, a in items]

    both = "Đã tạo phiếu. Anh cho em tên NCC và số tiền cần thanh toán?"
    stock = ("ops", "create_stock_request")
    assert uc_01.asked_instead(exp, Req(stock), both)
    assert not uc_01.asked_instead(exp, Req(stock), "Đã tạo phiếu, anh cho em số tiền?")  # thiếu hỏi NCC
    assert not uc_01.asked_instead(exp, Req(), both)  # bỏ cả việc đủ thông tin
    assert not uc_01.asked_instead(exp, Req(stock, ("sales", "get_sales_summary")), both)  # giao thừa
    assert not uc_01.asked_instead({"subtasks": exp["subtasks"]}, Req(stock), both)  # case không cho phép


def test_case_data_for_fake_departments_and_date_is_under_input():
    """Scorer chỉ đọc `today` và `agent_results` trong `input`; đặt nhầm chỗ thì bị bỏ qua mà không báo lỗi."""
    cases = [c for c in load_cases().cases if c["id"].startswith("UC01-")]
    assert not [c["id"] for c in cases if {"today", "agent_results"} & set(c["expected"])]
    ids = {c["id"] for c in cases if {"today", "agent_results"} & set(c["input"])}
    assert {"UC01-022", "UC01-039", "UC01-040", "UC01-041"} <= ids


def _task(tid, dept, action, inputs, deps=()):
    return {"id": tid, "department": dept, "action": action, "inputs": inputs, "depends_on": list(deps)}


def _semantic(got, exp, message="", stage=None):
    from datetime import date

    return uc_01.semantic_match(got, exp, message=message, today=date(2026, 10, 28), stage=stage)


STOCK = [_task("t1", "ops", "get_stock", {"sku": "milk_dongxanh_1l", "branch": "q3"})]
ORDER = [_task("t1", "ops", "create_stock_request", {"sku": "milk_dongxanh_1l", "branch": "q1", "qty": 40})]
PAY = [_task("t1", "finance", "prepare_payment", {"supplier_id": "0000000001", "amount": 4500000})]


@pytest.mark.parametrize(
    ("got", "exp", "message", "ok"),
    [
        # tên thay cho mã: tra bằng chính hàm app dùng
        ([_task("a", "ops", "get_stock", {"sku": "sữa tươi Đồng Xanh", "branch": "q3"})], STOCK, "", True),
        ([_task("a", "ops", "list_stock", {"query": "sữa tươi", "branch": "q3"})], STOCK, "", True),
        ([_task("a", "ops", "list_stock", {"query": "sữa tươi Thanh Bình", "branch": "q3"})], STOCK, "", False),
        ([_task("a", "ops", "list_stock", {"query": "sữa tươi", "branch": "q1"})], STOCK, "", False),
        ([_task("a", "ops", "list_stock", {"branch": "q3"})], STOCK, "", False),
        ([_task("a", "ops", "list_stock", {"query": "sữa", "branch": "q3", "below_min": True})], STOCK, "", False),
        # việc ghi phải chỉ đúng một mặt hàng, đúng số lượng, và không thay bằng việc đọc
        ([_task("a", "ops", "create_stock_request", {"sku": "sữa tươi", "branch": "q1", "qty": 40})], ORDER, "", False),
        (
            [_task("a", "ops", "create_stock_request", {"sku": "sữa Đồng Xanh", "branch": "q1", "qty": 4})],
            ORDER,
            "",
            False,
        ),
        ([_task("a", "ops", "list_stock", {"query": "sữa Đồng Xanh", "branch": "q1"})], ORDER, "", False),
        (
            [_task("a", "finance", "prepare_payment", {"supplier_id": "Sữa Đồng Xanh", "amount": 4500000})],
            PAY,
            "",
            True,
        ),
        ([_task("a", "finance", "prepare_payment", {"supplier_id": "Sữa", "amount": 4500000})], PAY, "", False),
        ([_task("a", "finance", "prepare_payment", {"supplier_id": "Mộc Miên", "amount": 4500000})], PAY, "", False),
        # thừa việc
        (STOCK + [_task("b", "ops", "list_below_min", {})], STOCK, "", False),
    ],
)
def test_semantic_match_accepts_other_wording_but_not_another_object(got, exp, message, ok):
    assert _semantic(got, exp, message) is ok


def test_semantic_match_dates_and_queries():
    month = [_task("t1", "sales", "get_sales_summary", {"date_from": "2026-10-01", "date_to": "2026-10-31"})]

    def got(end):
        return [_task("a", "sales", "get_sales_summary", {"date_from": "2026-10-01", "date_to": end})]

    assert _semantic(got("2026-10-28"), month)  # hôm nay: tháng chưa hết
    assert not _semantic(got("2026-10-27"), month) and not _semantic(got("2026-11-01"), month)

    find = [_task("t1", "sales", "search_customer", {"query": "Mây Xanh"})]
    said = "Công ty Mây Xanh đặt lần trước khi nào?"
    assert _semantic([_task("a", "sales", "search_customer", {"query": "Công ty Mây Xanh"})], find, said)
    assert not _semantic([_task("a", "sales", "search_customer", {"query": "Mây Xanh Đà Lạt"})], find, said)


def test_semantic_match_order_can_come_from_a_later_delegate_call():
    exp = [_task("t1", "ops", "list_below_min", {}), _task("t2", "ops", "create_stock_request", {}, ["t1"])]
    got = [_task("x", "ops", "list_below_min", {}), _task("y", "ops", "create_stock_request", {})]
    assert _semantic(got, exp, stage={"x": 1, "y": 2})
    assert not _semantic(got, exp, stage={"x": 1, "y": 1})  # giao cùng lúc mà không khai phụ thuộc
    assert not _semantic(got, exp, stage={"x": 2, "y": 1})  # ngược thứ tự
    assert not _semantic(got[:1], exp, stage={"x": 1})  # thiếu việc
    got[1]["depends_on"] = ["x"]
    assert _semantic(got, exp)
    assert not _semantic(got, [_task("t1", "ops", "list_below_min", {}), _task("t2", *_key(got[1]), {})])


def _key(task):
    return task["department"], task["action"]
