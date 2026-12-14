from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from opsagent.actions.schemas import ActionResult
from opsagent.api.chat_threads import ChatThreadStore
from opsagent.api.demo_agent import DemoOpsAgent, DraftAssistantTurn, _filter_evidenced_updates, _localize_draft_reply
from opsagent.api.workspace_routes import workspace_router
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import ErrorInfo, Identity, OpsRequest
from opsagent.core.trace import Tracer
from opsagent.graph.catalog import load_catalog, render_field_metadata

ME = Identity(user_id="emp_002", department="hr", role="manager", branch="hq", channel="web", channel_user_id="test")


def _open_leave_draft(tmp_path):
    db_dir = tmp_path / "var"
    agent = DemoOpsAgent(llm=FakeLLMClient(default_response="{}"), db_dir=db_dir)
    agent.threads.ensure_thread("leave_thread", ME.user_id, title="Xin nghỉ phép")
    draft = {
        "draft_id": "leave_draft",
        "action": "hr.review_leave",
        "title": "Đơn nghỉ phép",
        "inputs": {"reason": "", "date_from": "", "date_to": "", "leave_type": "", "session": ""},
        "missing": ["reason", "date_from", "date_to", "leave_type", "session"],
        "status": "active",
    }
    revision = agent.threads.save_active_draft(ME.user_id, "leave_thread", draft, expected_revision=0)
    assert revision == 1
    return agent, draft


def _run_active_turn(agent, tmp_path, draft, message, decision):
    agent._draft_assistant_decision = lambda **_kwargs: decision
    return agent._handle_active_draft_turn(
        draft={**draft, "revision": 1},
        message=message,
        identity=ME,
        run_id="draft_turn_test",
        thread_id="leave_thread",
        tracer=Tracer("draft_turn_test", root=tmp_path / "traces"),
    )


def test_field_metadata_is_vietnamese_and_leave_reason_is_required():
    catalog = load_catalog()
    leave = catalog["hr"]["review_leave"]

    assert leave.field_metadata["leave_type"]["label_vi"] == "Loại phép"
    assert [choice["label_vi"] for choice in leave.field_metadata["leave_type"]["choices"]] == [
        "Phép năm",
        "Nghỉ không lương",
    ]
    assert leave.field_metadata["reason"]["required"] is True
    assert "date_from: Ngày bắt đầu" in render_field_metadata(catalog)


def test_draft_reply_localizes_schema_keys_and_removes_mid_reply_greeting():
    metadata = load_catalog()["hr"]["review_leave"].field_metadata
    reply = "Thanks. date_from was saved. Chào bạn, hãy chọn leave_type nhé."
    localized = _localize_draft_reply(reply, metadata)

    assert "date_from" not in localized and "leave_type" not in localized
    assert "Chào bạn" not in localized


def test_submitting_active_draft_succeeds_after_atomic_close(tmp_path):
    store = ChatThreadStore(tmp_path / "var")
    store.ensure_thread("leave_thread", ME.user_id, title="Leave")
    draft = {
        "draft_id": "leave_draft",
        "action": "hr.review_leave",
        "title": "Leave request",
        "inputs": {
            "reason": "Kính đề nghị được nghỉ phép để đi khám bệnh.",
            "date_from": "2026-12-16",
            "date_to": "2026-12-16",
            "leave_type": "annual",
            "session": "full_day",
        },
        "missing": [],
        "status": "active",
    }
    revision = store.save_active_draft(ME.user_id, "leave_thread", draft, expected_revision=0)

    class _Executor:
        def run(self, identity, name, inputs, *, via):
            assert identity.user_id == ME.user_id and name == "hr.review_leave"
            assert inputs == draft["inputs"] and via == "manual"
            return ActionResult(
                action=name,
                status="waiting_approval",
                summary="Leave request sent for approval.",
                approval_id="APR-LEAVE",
                run_id="test",
            )

    app = FastAPI()

    def session(_request: Request):
        return {"identity": ME.model_dump(mode="json")}

    app.include_router(
        workspace_router(
            session,
            root=tmp_path,
            executor_factory=_Executor,
            draft_store_provider=lambda: store,
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/actions/hr.review_leave",
            json={
                "inputs": draft["inputs"],
                "draft_id": "leave_draft",
                "thread_id": "leave_thread",
                "revision": revision,
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "waiting_approval"
    turns = store.get_thread(ME.user_id, "leave_thread")["turns"]
    assert turns[-1]["assistant_answer"] == "Leave request sent for approval."
    assert turns[-1]["meta"]["approval_id"] == "APR-LEAVE"


def test_validation_failure_reopens_draft_and_persists_form_values(tmp_path):
    store = ChatThreadStore(tmp_path / "var")
    store.ensure_thread("leave_thread", ME.user_id, title="Leave")
    draft = {
        "draft_id": "leave_draft",
        "action": "hr.review_leave",
        "title": "Leave request",
        "inputs": {"reason": "", "date_from": "", "date_to": "", "leave_type": "", "session": ""},
        "missing": ["reason", "date_from", "date_to", "leave_type", "session"],
        "status": "active",
    }
    revision = store.save_active_draft(ME.user_id, "leave_thread", draft, expected_revision=0)

    class _Executor:
        def run(self, _identity, name, _inputs, *, via):
            return ActionResult(
                action=name,
                status="failed",
                summary="Đơn chưa được gửi: HR chưa có lịch ca cho ngày đã chọn.",
                error=ErrorInfo(code="validation_failed", message="HR chưa có lịch ca."),
                run_id="act_validation",
                via=via,
            )

    def session(_request: Request):
        return {"identity": ME.model_dump(mode="json")}

    app = FastAPI()
    app.include_router(
        workspace_router(
            session,
            root=tmp_path,
            executor_factory=_Executor,
            draft_store_provider=lambda: store,
        )
    )
    submitted = {
        "reason": "Kính đề nghị được nghỉ phép để đi khám bệnh.",
        "date_from": "2026-10-29",
        "date_to": "2026-10-30",
        "leave_type": "annual",
        "session": "full_day",
    }
    with TestClient(app) as client:
        response = client.post(
            "/api/actions/hr.review_leave",
            json={"inputs": submitted, "draft_id": "leave_draft", "thread_id": "leave_thread", "revision": revision},
        )

    current = store.get_draft_state(ME.user_id, "leave_thread")["draft"]
    turns = store.get_thread(ME.user_id, "leave_thread")["turns"]
    assert response.status_code == 200 and response.json()["status"] == "failed"
    assert current["status"] == "active" and current["inputs"] == submitted
    assert current["revision"] == 2
    assert turns[-1]["assistant_answer"] == response.json()["summary"]


def test_unrelated_read_request_runs_normal_router_and_preserves_draft(tmp_path):
    agent, draft = _open_leave_draft(tmp_path)
    agent._draft_assistant_decision = lambda **_kwargs: DraftAssistantTurn(
        intent="other_request", reply="Tôi sẽ tra cứu số ngày phép còn lại."
    )
    seen = {}

    def invoke(state, *, config):
        seen.update(state)
        return {
            "request": OpsRequest(intent="leave_balance", route="sop"),
            "final_answer": "Bạn còn 5 ngày phép năm.",
            "results": {},
            "pending_approvals": [],
            "errors": [],
        }

    agent.graph.invoke = invoke
    result = agent.run(
        "Tôi còn mấy ngày phép?",
        identity=ME,
        run_id="leave_balance_test",
        tracer=Tracer("leave_balance_test", root=tmp_path / "traces"),
        inputs={"thread_id": "leave_thread"},
    )
    current = agent.threads.get_draft_state(ME.user_id, "leave_thread")["draft"]

    assert result["answer"] == "Bạn còn 5 ngày phép năm."
    assert result["active_draft"]["draft_id"] == draft["draft_id"]
    assert current["revision"] == 1 and current["inputs"] == draft["inputs"]
    assert seen["context_summary"] == "" and seen["history"] == []


def test_leave_reason_update_requires_user_evidence():
    metadata = load_catalog()["hr"]["review_leave"].field_metadata
    unsupported = _filter_evidenced_updates(
        "hr.review_leave",
        {"reason": "Kính đề nghị nghỉ phép do việc cá nhân."},
        {"reason": "Em xin nghỉ phép được không?"},
        "Em xin nghỉ phép được không?",
        metadata,
    )
    supported = _filter_evidenced_updates(
        "hr.review_leave",
        {"reason": "Kính đề nghị nghỉ phép do có việc gia đình."},
        {"reason": "việc gia đình"},
        "Em xin nghỉ vì việc gia đình.",
        metadata,
    )

    assert unsupported == {}
    assert supported["reason"].startswith("Kính đề nghị")


def test_leave_fields_cannot_be_inferred_from_a_generic_leave_request():
    metadata = load_catalog()["hr"]["review_leave"].field_metadata
    updates = {
        "reason": "Kính đề nghị nghỉ phép do việc cá nhân.",
        "date_from": "2026-12-15",
        "date_to": "2026-12-15",
        "leave_type": "annual",
        "session": "full_day",
    }
    evidence = {key: "Em xin nghỉ phép được không?" for key in updates}

    assert (
        _filter_evidenced_updates("hr.review_leave", updates, evidence, "Em xin nghỉ phép được không?", metadata) == {}
    )


def test_field_question_keeps_active_draft_and_revision_unchanged(tmp_path):
    agent, draft = _open_leave_draft(tmp_path)
    decision = DraftAssistantTurn(intent="explain", reply="Loại phép gồm phép năm hoặc nghỉ không lương.")

    result = _run_active_turn(agent, tmp_path, draft, "Trường gì?", decision)
    current = agent.threads.get_draft_state(ME.user_id, "leave_thread")["draft"]

    assert result["answer"] == decision.reply
    assert current["revision"] == 1
    assert current["inputs"] == draft["inputs"]


def test_date_answer_updates_only_date_and_keeps_reason_missing(tmp_path):
    agent, draft = _open_leave_draft(tmp_path)
    decision = DraftAssistantTurn(
        intent="update",
        reply="Mình đã ghi ngày bắt đầu. Bạn cho biết lý do xin nghỉ nhé.",
        updates={"date_from": "2026-12-15"},
        evidence={"date_from": "15/12/2026"},
    )

    result = _run_active_turn(agent, tmp_path, draft, "Ngày 15/12/2026", decision)
    current = agent.threads.get_draft_state(ME.user_id, "leave_thread")["draft"]

    assert result["active_draft"]["revision"] == 2
    assert current["inputs"]["date_from"] == "2026-12-15"
    assert current["inputs"]["reason"] == ""
    assert "reason" in current["missing"]


def test_formal_reason_is_saved_only_when_reason_is_explicit(tmp_path):
    agent, draft = _open_leave_draft(tmp_path)
    unsupported = DraftAssistantTurn(
        intent="update",
        reply="Bạn cho biết lý do xin nghỉ nhé.",
        updates={"reason": "Kính đề nghị nghỉ phép do việc cá nhân."},
        evidence={},
    )

    _run_active_turn(agent, tmp_path, draft, "Em xin nghỉ phép được không?", unsupported)
    current = agent.threads.get_draft_state(ME.user_id, "leave_thread")["draft"]
    assert current["revision"] == 1 and current["inputs"]["reason"] == ""

    supported = DraftAssistantTurn(
        intent="update",
        reply="Mình đã cập nhật lý do.",
        updates={"reason": "Kính đề nghị nghỉ phép do có việc gia đình."},
        evidence={"reason": "việc gia đình"},
    )
    _run_active_turn(agent, tmp_path, draft, "Em xin nghỉ vì việc gia đình.", supported)
    current = agent.threads.get_draft_state(ME.user_id, "leave_thread")["draft"]
    assert current["revision"] == 2
    assert current["inputs"]["reason"] == supported.updates["reason"]
