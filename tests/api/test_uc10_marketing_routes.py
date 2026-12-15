"""Kiểm luồng Web, Orchestrator và Google Calendar thử nghiệm của UC-10."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.api.demo_agent import DemoOpsAgent
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, OpsRequest, Subtask
from opsagent.core.trace import Tracer
from opsagent.marketing.calendar import GoogleCalendar
from opsagent.policy.audit import audit_path
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore
from scripts.seed import seed
from tests.test_hr_api import DemoWorkflow

ROOT = Path(__file__).resolve().parents[2]
DRAFT_REQUEST = {"month": "2026-12", "channels": ["facebook"], "brief": "Giới thiệu Cà phê sữa"}
POST = {
    "publish_date": "2026-12-21",
    "publish_time": "08:30",
    "channel": "facebook",
    "topic": "Cà phê sữa",
    "product_ids": ["drink_milk"],
    "key_message": "Ghé Gỗ Mộc thưởng thức Cà phê sữa",
    "cta": "Ghé Gỗ Mộc hôm nay",
    "draft": "Cà phê sữa giá 35.000 đồng mỗi ly. Ghé Gỗ Mộc hôm nay nhé.",
    "promotion_claims": [],
}
BRAND = json.dumps(
    {
        "voice": True,
        "clarity": True,
        "cta": True,
        "feedback": "Pass.",
        "product_mentions": ["Cà phê sữa"],
        "offer_statements": [],
    }
)


@pytest.fixture(scope="module")
def retrieval(tmp_path_factory):
    store = KbStore(tmp_path_factory.mktemp("uc10-calendar-kb"), HashEmbedder())
    ingest(ROOT / "data/kb", store)
    return HybridRetriever(store, NoRerank())


@pytest.fixture
def env(tmp_path, retrieval, monkeypatch):
    db_dir = tmp_path / "db"
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    seed(output=db_dir)
    fake_calendar = {"events": {}, "requests": [], "fail_second": False, "posted": 0}

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer fake-calendar-access-token"
        assert request.url.host == "www.googleapis.com"
        fake_calendar["requests"].append(request)
        if request.method == "GET":
            return httpx.Response(200, json=fake_calendar["events"][request.url.path.split("/")[-1]])
        event = json.loads(request.content)
        assert request.url.params["sendUpdates"] == "none" and "attendees" not in event
        assert "@group.calendar.google.com" in request.url.path
        if event["id"] in fake_calendar["events"]:
            return httpx.Response(409)
        fake_calendar["posted"] += 1
        if fake_calendar["fail_second"] and fake_calendar["posted"] == 2:
            return httpx.Response(503)
        fake_calendar["events"][event["id"]] = event
        return httpx.Response(200, json=event)

    llm = FakeLLMClient()
    calendar = GoogleCalendar(
        "marketing-demo@group.calendar.google.com",
        "fake-calendar-access-token",
        transport=httpx.MockTransport(transport),
    )
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=DemoWorkflow,
        db_dir=db_dir,
        schedule_dir=db_dir,
        llm=llm,
        marketing_retriever=retrieval,
        marketing_calendar=calendar,
    )
    with TestClient(app) as client:
        yield client, llm, fake_calendar, db_dir


def _login(client, code):
    response = client.post("/api/login", json={"code": code})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def _draft(client, llm, csrf, posts=None):
    posts = posts or [POST]
    llm.responses.extend([json.dumps({"month": "2026-12", "posts": posts}), *([BRAND] * len(posts))])
    response = client.post("/api/marketing/plans", json=DRAFT_REQUEST, headers=csrf)
    assert response.status_code == 200, response.text
    return response.json()["plan_id"]


def _submit(client, plan, csrf):
    response = client.post(f"/api/marketing/plans/{plan}/submit", headers=csrf)
    assert response.status_code == 200, response.text
    return response.json()["approval_id"]


def test_web_draft_submit_and_human_approval_publish_only_once(env):
    client, llm, calendar, _ = env
    staff = _login(client, "marketing")
    response = client.get("/marketing")
    assert response.status_code == 200 and "innerHTML" not in response.text
    assert client.post("/api/marketing/plans", json=DRAFT_REQUEST).status_code == 403
    plan = _draft(client, llm, staff)
    assert calendar["requests"] == []
    forged = client.post("/api/marketing/plans", json={**DRAFT_REQUEST, "approver_user_id": "emp_036"}, headers=staff)
    assert forged.status_code == 422
    approval = _submit(client, plan, staff)
    assert _submit(client, plan, staff) == approval
    decision = f"/api/assistant/approvals/{approval}/decision"
    assert client.post(decision, json={"decision": "approved"}, headers=staff).status_code == 403
    assert calendar["requests"] == []

    other = _login(client, "ketoan")
    assert client.get("/api/marketing/plans").status_code == 403
    assert client.post(decision, json={"decision": "approved"}, headers=other).status_code == 403
    lead = _login(client, "marketingtruong")
    assert client.get("/api/marketing/plans", params={"plan_id": plan}).json()["items"][0]["approval_id"] == approval
    sync = f"/api/marketing/approvals/{approval}/sync"
    assert client.post(sync, headers=lead).status_code == 409
    assert calendar["requests"] == []
    reviewed = client.post(decision, json={"decision": "approved"}, headers=lead)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["workflow_result"]["calendar_status"] == "synced"
    assert len(calendar["events"]) == 1
    event = next(iter(calendar["events"].values()))
    assert event["start"]["dateTime"] == "2026-12-21T08:30:00+07:00"
    assert event["extendedProperties"]["private"]["opsagentApproval"] == approval
    assert client.post(decision, json={"decision": "approved"}, headers=lead).json()["transitioned"] is False
    assert client.post(sync, headers=lead).json()["calendar_status"] == "synced"
    assert len(calendar["requests"]) == 1


@pytest.mark.parametrize("change_manager", [False, True])
def test_failed_calendar_save_retries_without_duplicate_and_rejection_never_writes(env, change_manager):
    client, llm, calendar, db_dir = env
    staff = _login(client, "marketing")
    first = _submit(client, _draft(client, llm, staff), staff)
    plan = _draft(client, llm, staff, [POST, {**POST, "publish_time": "12:30"}])
    second = _submit(client, plan, staff)
    plan_path = f"/api/marketing/plans?plan_id={plan}"
    original = client.get(plan_path).json()["items"][0]["review"]
    lead = _login(client, "marketingtruong")
    path = "/api/assistant/approvals"
    rejected = client.post(
        f"{path}/{first}/decision", json={"decision": "rejected", "note": "Xem lại lịch."}, headers=lead
    )
    assert rejected.status_code == 200
    assert calendar["requests"] == []
    calendar["fail_second"] = True
    approved = client.post(f"{path}/{second}/decision", json={"decision": "approved"}, headers=lead).json()
    assert approved["approval"]["status"] == "approved"
    assert approved["workflow_result"]["calendar_status"] == "sync_failed"
    assert len(calendar["events"]) == 1
    sync_path = f"/api/marketing/approvals/{second}/sync"
    if change_manager:
        with closing(sqlite3.connect(db_dir / "hr.db")) as hr, hr:
            hr.execute("UPDATE employees SET department = 'marketing', role = 'manager' WHERE employee_id = 'emp_008'")
            hr.execute("UPDATE departments SET manager_id = 'emp_008' WHERE department_id = 'marketing'")
        assert client.post(sync_path, headers=lead).status_code == 403
        with closing(sqlite3.connect(db_dir / "hr.db")) as hr, hr:
            hr.execute("UPDATE employees SET status = 'inactive' WHERE employee_id = 'emp_007'")
        staff = _login(client, "marketing")
        assert client.post(sync_path, headers=staff).status_code == 403
        lead = _login(client, "cskh")
        assert client.post(f"{path}/{second}/decision", headers=lead, json={"decision": "approved"}).status_code == 403
    item = client.get(plan_path).json()["items"][0]
    assert item["approval_id"] == second and item["approver_user_id"] == "emp_007"
    assert item["review"] == original and item["can_retry_sync"] is True
    synced = client.post(sync_path, headers=lead)
    assert synced.json()["calendar_status"] == "synced", synced.text
    assert len(calendar["events"]) == 2
    assert [req.method for req in calendar["requests"]] == ["POST", "POST", "POST", "GET", "POST"]
    assert client.post(sync_path, headers=lead).json()["calendar_status"] == "synced"
    assert len(calendar["requests"]) == 5
    staff = _login(client, "marketing")
    item = client.get(plan_path).json()["items"][0]
    assert item["calendar_status"] == "synced" and item["approval_status"] == "approved"
    assert item["approver_user_id"] == "emp_007" and item["review"] == original


def test_needs_review_cannot_be_submitted(env):
    client, llm, calendar, _ = env
    llm.responses.extend([json.dumps({"month": "2026-12", "posts": [POST]}), "{}"])
    staff = _login(client, "marketing")
    draft = client.post("/api/marketing/plans", json=DRAFT_REQUEST, headers=staff).json()
    assert draft["review"]["status"] == "needs_review"
    assert client.post(f"/api/marketing/plans/{draft['plan_id']}/submit", headers=staff).status_code == 409
    assert calendar["requests"] == []


def test_designated_approver_without_marketing_manager_role_is_audited(env):
    client, llm, calendar, db_dir = env
    staff = _login(client, "marketing")
    approval_id = _submit(client, _draft(client, llm, staff), staff)
    service = ApprovalService(approvals_db=db_dir / "approvals.db")
    designated = Identity(
        user_id="emp_007", department="marketing", role="staff", branch="hq", channel="web", channel_user_id="mkt"
    )
    with pytest.raises(ApprovalServiceError) as error:
        service.decide(designated, approval_id, "approved")
    assert error.value.status_code == 403
    assert service.get_approval(designated, approval_id)["status"] == "pending_approval"
    assert calendar["requests"] == []
    records = [json.loads(line) for line in audit_path().read_text(encoding="utf-8").splitlines()]
    assert any(
        row["user_id"] == designated.user_id
        and row["tool"] == "approval:marketing_content_plan"
        and row["decision"] == "deny"
        and row["reason"] == "not_marketing_manager"
        for row in records
    )


@pytest.mark.parametrize("former_status", ["inactive", "active"])
def test_owner_can_transfer_pending_approval_after_manager_changes(env, former_status):
    client, llm, calendar, db_dir = env
    staff = _login(client, "marketing")
    plan_id = _draft(client, llm, staff)
    path = f"/api/marketing/plans?plan_id={plan_id}"
    original = client.get(path).json()["items"][0]["review"]
    approval_id = _submit(client, plan_id, staff)
    assert client.get(path).json()["items"][0]["can_reassign"] is False
    decision = f"/api/assistant/approvals/{approval_id}/decision"

    former = _login(client, "marketingtruong")
    with closing(sqlite3.connect(db_dir / "hr.db")) as hr, hr:
        hr.execute("UPDATE employees SET department = 'marketing', role = 'manager' WHERE employee_id = 'emp_008'")
        hr.execute("UPDATE departments SET manager_id = 'emp_008' WHERE department_id = 'marketing'")
        hr.execute("UPDATE employees SET status = ? WHERE employee_id = 'emp_007'", (former_status,))
    blocked = client.post(decision, headers=former, json={"decision": "approved"})
    assert blocked.status_code == (401 if former_status == "inactive" else 403)
    assert calendar["requests"] == []

    staff = _login(client, "marketing")
    assert client.get(path).json()["items"][0]["can_reassign"] is True
    assert _submit(client, plan_id, staff) == approval_id
    assert _submit(client, plan_id, staff) == approval_id
    moved = client.get(path).json()["items"][0]
    assert moved["approval_status"] == "pending_approval"
    assert moved["approver_user_id"] == "emp_008"
    assert moved["can_reassign"] is False
    assert moved["review"] == original
    assert calendar["requests"] == []

    new_lead = _login(client, "cskh")
    assert client.get(path).json()["items"][0]["review"] == original
    approved = client.post(decision, headers=new_lead, json={"decision": "approved"})
    assert approved.status_code == 200, approved.text
    assert len(calendar["events"]) == 1

    with closing(sqlite3.connect(db_dir / "hr.db")) as hr, hr:
        hr.execute("UPDATE employees SET status = 'active' WHERE employee_id = 'emp_007'")
        hr.execute("UPDATE departments SET manager_id = 'emp_007' WHERE department_id = 'marketing'")
    staff = _login(client, "marketing")
    assert _submit(client, plan_id, staff) == approval_id
    final = client.get(path).json()["items"][0]
    assert (final["approval_status"], final["approver_user_id"]) == ("approved", "emp_008")


@pytest.mark.parametrize(
    ("channels", "expected"),
    [
        ("facebook", ["facebook"]),
        (" Facebook , ", ["facebook"]),
        ([" Facebook ", "", "Instagram"], ["facebook", "instagram"]),
    ],
)
def test_orchestrator_creates_only_a_draft(env, retrieval, channels, expected):
    _, _, calendar, db_dir = env
    request = OpsRequest(
        intent="marketing.generate_content_plan",
        route="single",
        departments=["marketing"],
        subtasks=[
            Subtask(
                id="t1",
                department="marketing",
                action="generate_content_plan",
                inputs={"month": "2026-12", "channels": channels, "brief": "Giới thiệu Cà phê sữa"},
            )
        ],
    )
    posts = [{**POST, "channel": channel} for channel in expected]
    llm = FakeLLMClient(
        [request.model_dump_json(), json.dumps({"month": "2026-12", "posts": posts}), *([BRAND] * len(posts))]
    )
    identity = Identity(
        user_id="emp_036", department="marketing", role="staff", branch="hq", channel="web", channel_user_id="mkt"
    )
    agent = DemoOpsAgent(llm=llm, db_dir=db_dir, retriever=retrieval)
    try:
        result = agent.run(
            "Lên lịch nội dung tháng 12 trên Facebook",
            identity=identity,
            run_id="mkt_test",
            tracer=Tracer("mkt_test", root=db_dir / "traces"),
            inputs={},
        )
        assert result["route"] == "single", result
        output = result["results"]["t1"]["output"]
        assert output["review_status"] == "ready_for_approval", result
        assert output["url"] == "/marketing?plan=" + output["plan_id"]
        assert calendar["requests"] == []
    finally:
        agent.close()
