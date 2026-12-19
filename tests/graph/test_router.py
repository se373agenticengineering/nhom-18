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
                "inputs": {"sku": "x", "qty": 1},
            }
        ],
    )
    errs = check(d)
    assert any("missing inputs ['branch']" in e for e in errs)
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


def test_prompt_co_nguoi_gui_ngay_va_chi_nhanh(monkeypatch):
    """Thiếu các dữ kiện này thì model thật hỏi lại mã nhân viên, ngày, chi nhánh."""
    from opsagent.graph.classify import build_messages

    monkeypatch.setenv("OPSAGENT_TODAY", "2026-10-28")
    msgs = build_messages("Em còn bao nhiêu ngày phép?", ME, CATALOG, [])
    # dữ kiện người gửi nằm ở tin ngữ cảnh riêng sau prompt chung (để prompt chung dùng chung cache), không ở system
    system, context = msgs[0].content, msgs[1].content
    assert "emp_012" not in system and "2026-10-28" not in system
    assert "user_id: emp_012" in context
    assert "today: 2026-10-28 (Wednesday)" in context
    assert "branch: q1" in context


def test_moi_khoa_missing_info_co_nhan_tieng_viet():
    from opsagent.graph.classify import MISSING_KEYS
    from opsagent.graph.router import MISSING_LABELS

    assert set(MISSING_KEYS) <= set(MISSING_LABELS)


def test_don_nghi_dung_gio_he_thong_co_mui_gio(monkeypatch):
    """HR từ chối thời điểm thiếu múi giờ, nên không dùng giá trị model điền."""
    from datetime import datetime

    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask

    monkeypatch.setenv("OPSAGENT_TODAY", "2026-10-28")
    seen = {}

    class Workflow:
        def review(self, identity, message, submitted_at, request_approval):
            seen["at"] = datetime.fromisoformat(submitted_at)
            return {"approval_id": "apr_1", "output": {}}

    inputs = {"message": "xin nghỉ", "submitted_at": "2020-01-01"}
    task = Subtask(id="t1", department="hr", action="review_leave", inputs=inputs)
    _default_hr_handler(Workflow())(task, ME)
    assert seen["at"].tzinfo is not None
    assert seen["at"].date().isoformat() == "2026-10-28"


def test_don_nghi_can_bo_sung_hien_ly_do_cua_hr():
    """HR trả `error: None` khi cần thêm thông tin; không được thành lỗi nội bộ."""
    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask

    class Workflow:
        def review(self, *args, **kwargs):
            output = {"recommendation": "needs_info", "reasons": ["Thiếu lịch ca."]}
            return {"approval_id": None, "error": None, "output": output}

    task = Subtask(id="t1", department="hr", action="review_leave", inputs={"message": "xin nghỉ"})
    res = _default_hr_handler(Workflow())(task, ME)
    assert (res.status, res.summary) == ("done", "Thiếu lịch ca.")


def test_don_nghi_thieu_truong_yeu_cau_bo_sung_kem_vi_du():
    """Input có cấu trúc thiếu bất kỳ trường bắt buộc nào -> hỏi ngay kèm ví dụ, không gọi HRWorkflow.review."""
    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask

    called = False

    class NeverCalledWorkflow:
        def review(self, *args, **kwargs):  # pragma: no cover
            nonlocal called
            called = True
            return {}

    handler = _default_hr_handler(NeverCalledWorkflow())

    # 1. Chỉ có date_from, date_to -> thiếu leave_type, session, reason
    res_dates_only = handler(
        Subtask(
            id="t1",
            department="hr",
            action="review_leave",
            inputs={"date_from": "2026-12-19", "date_to": "2026-12-19"},
        ),
        ME,
    )
    assert not called
    assert res_dates_only.status == "done"
    assert res_dates_only.output["recommendation"] == "needs_info"
    assert set(res_dates_only.output["missing_info"]) == {"leave_type", "session", "reason"}
    assert "phép năm, nghỉ không lương" in res_dates_only.summary
    assert "cả ngày, buổi sáng, buổi chiều" in res_dates_only.summary
    assert "bận việc gia đình" in res_dates_only.summary

    # 2. Có thêm reason, session nhưng thiếu leave_type -> không gọi review để LLM tự đoán phép năm
    res_no_type = handler(
        Subtask(
            id="t2",
            department="hr",
            action="review_leave",
            inputs={
                "date_from": "2026-12-31",
                "date_to": "2026-12-31",
                "reason": "Đi khám bệnh",
                "session": "full_day",
            },
        ),
        ME,
    )
    assert not called
    assert res_no_type.status == "done"
    assert res_no_type.output["missing_info"] == ["leave_type"]
    assert "phép năm, nghỉ không lương" in res_no_type.summary

    # 3. Thiếu session hoặc session không nhận ra ("nửa ngày") -> hỏi lại, không tự mặc định full_day
    for session_val in (None, "nửa ngày"):
        inputs = {
            "date_from": "2026-12-31",
            "date_to": "2026-12-31",
            "leave_type": "annual",
            "reason": "Đi khám bệnh",
        }
        if session_val is not None:
            inputs["session"] = session_val
        res_bad_session = handler(
            Subtask(id="t3", department="hr", action="review_leave", inputs=inputs),
            ME,
        )
        assert not called
        assert res_bad_session.status == "done"
        assert res_bad_session.output["missing_info"] == ["session"]
        assert "cả ngày, buổi sáng, buổi chiều" in res_bad_session.summary

    # 4. Đủ ngày, loại phép, buổi nghỉ nhưng thiếu lý do -> hỏi lý do ngay
    res_no_reason = handler(
        Subtask(
            id="t4",
            department="hr",
            action="review_leave",
            inputs={
                "date_from": "2026-12-19",
                "date_to": "2026-12-19",
                "leave_type": "annual",
                "session": "full_day",
            },
        ),
        ME,
    )
    assert not called
    assert res_no_reason.status == "done"
    assert res_no_reason.output["missing_info"] == ["reason"]
    assert "bận việc gia đình" in res_no_reason.summary


def test_don_nghi_du_truong_structured_truyen_form_va_khop_skill():
    """Input structured đủ trường dựng msg khớp HRAgent.matches_skill và truyền form sang HRWorkflow."""
    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask
    from opsagent.hr.agent import HRAgent

    seen: dict = {}

    class Workflow:
        def review(self, identity, message, submitted_at, request_approval, form=None):
            seen["message"] = message
            seen["form"] = form
            return {
                "approval_id": "apr_leave_1",
                "output": {"recommendation": "recommend_approve", "requested_days": 1},
            }

    task = Subtask(
        id="t1",
        department="hr",
        action="review_leave",
        inputs={
            "reason": "Bận việc gia đình",
            "date_from": "2026-12-19",
            "date_to": "2026-12-19",
            "leave_type": "annual",
            "session": "full_day",
        },
    )
    res = _default_hr_handler(Workflow())(task, ME)
    assert res.status == "waiting_approval"
    assert res.approval_id == "apr_leave_1"
    assert HRAgent.matches_skill(seen["message"])
    assert seen["form"] == {
        "date_from": "2026-12-19",
        "date_to": "2026-12-19",
        "leave_type": "annual",
        "session": "full_day",
    }


def test_don_nghi_hr_tra_missing_session_hien_vi_du_buoi_nghi():
    """Khi HRWorkflow trả needs_info kèm missing_info=['session'] (input legacy), hiển thị ví dụ buổi nghỉ."""
    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask

    class Workflow:
        def review(self, *args, **kwargs):
            return {
                "approval_id": None,
                "error": None,
                "output": {
                    "recommendation": "needs_info",
                    "missing_info": ["session"],
                    "reasons": ["Cần làm rõ: session"],
                },
            }

    task = Subtask(
        id="t1",
        department="hr",
        action="review_leave",
        inputs={"message": "Xin nghỉ phép năm nửa ngày 19/12/2026 khám bệnh"},
    )
    res = _default_hr_handler(Workflow())(task, ME)
    assert res.status == "done"
    assert "cả ngày, buổi sáng, buổi chiều" in res.summary


def test_don_nghi_thieu_lich_ca_giu_ly_do_cua_hr():
    """Khi HR trả missing_info=['shift_schedule'] (nhân viên không tự điền được), giữ nguyên lý do của HR."""
    from opsagent.api.demo_agent import _default_hr_handler
    from opsagent.core.schemas import Subtask

    hr_reason = "Thiếu lịch ca cho ngày làm việc; cần HR bổ sung trước khi đề xuất."

    class Workflow:
        def review(self, *args, **kwargs):
            return {
                "approval_id": None,
                "error": None,
                "output": {
                    "recommendation": "needs_info",
                    "missing_info": ["shift_schedule"],
                    "reasons": [hr_reason],
                },
            }

    task = Subtask(
        id="t1",
        department="hr",
        action="review_leave",
        inputs={
            "reason": "Bận việc gia đình",
            "date_from": "2026-12-31",
            "date_to": "2026-12-31",
            "leave_type": "annual",
            "session": "full_day",
        },
    )
    res = _default_hr_handler(Workflow())(task, ME)
    assert res.status == "done"
    assert res.summary == hr_reason
    assert "shift schedule" not in res.summary


def test_reject_handler_overrides_default_answer():
    seen: dict = {}

    def custom_reject(message, identity, request):
        seen["message"] = message
        seen["user_id"] = identity.user_id
        seen["route"] = request.route
        return "Mình khoẻ, cảm ơn bạn đã hỏi thăm!"

    state, _ = run([req(intent="smalltalk", route="reject")], reject_handler=custom_reject)
    assert state["final_answer"] == "Mình khoẻ, cảm ơn bạn đã hỏi thăm!"
    assert seen == {"message": "kho q1 còn bao nhiêu sữa", "user_id": ME.user_id, "route": "reject"}
