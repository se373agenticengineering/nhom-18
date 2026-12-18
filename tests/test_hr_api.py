"""HTTP session boundary tests; workflow behavior has its own integration tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.policy import audit

FIXTURES = Path(__file__).resolve().parents[1] / "data/hr"


class DemoWorkflow:
    """Record identity reaching the service without duplicating HR business rules."""

    def __init__(self, data_dir, fixture_dir):
        self.calls = []
        self.closed = False

    def close(self):
        self.closed = True

    def review(self, identity, message, submitted_at, **kwargs):
        self.calls.append((identity, message, submitted_at, kwargs))
        return {
            "run_id": "run_demo",
            "status": "done",
            "output": {"recommendation": "recommend_approve"},
        }

    def approvals(self, identity):
        return []

    def resume(self, identity, approval_id, decision, note):
        if identity["user_id"] != "emp_011":
            return {
                "error": {
                    "code": "policy_denied",
                    "message": "Wrong approver",
                    "retryable": False,
                }
            }
        return {"status": "done", "approval_id": approval_id}

    def attendance(self, identity, branch, date_from, date_to):
        if identity["role"] == "staff":
            return {
                "error": {
                    "code": "policy_denied",
                    "message": "HR only",
                    "retryable": False,
                }
            }
        return {"status": "done", "output": {"anomalies": []}}


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, FIXTURES, workflow_factory=DemoWorkflow)
    with TestClient(app) as test_client:
        yield test_client


def login(client, code="nhanvien-012"):
    response = client.post("/api/login", json={"code": code})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_hr_page_uses_workspace_shell(client):
    response = client.get("/hr")
    assert response.status_code == 200
    assert "/web/app.js" in response.text
    assert "/api/leave" in response.text
    assert 'id: "leave-msg"' in response.text
    assert "clarifyForm" in response.text
    assert "ws-chips" in response.text
    assert "innerHTML" not in response.text


def test_non_demo_requires_real_auth_adapter(tmp_path):
    with pytest.raises(ValueError, match="authentication"):
        create_app(tmp_path, FIXTURES, demo=False)


def test_login_uses_server_identity_and_opaque_cookie(client):
    headers = login(client)
    identity = client.get("/api/me").json()["identity"]
    assert identity["user_id"] == "emp_012"
    assert identity["role"] == "staff"
    assert "emp_012" not in client.cookies.get("gomoc_demo_session")
    response = client.post(
        "/api/leave",
        headers=headers,
        json={
            "message": "Xin nghỉ phép năm ngày 2/11/2026",
            "submitted_at": "2026-10-31T09:00:00+07:00",
        },
    )
    assert response.status_code == 200
    assert client.app.state.workflow.calls[0][0] == identity


def test_invalid_login_and_client_supplied_role_are_rejected(client):
    assert client.post("/api/login", json={"code": "emp_011"}).status_code == 401
    assert client.post("/api/login", json={"code": "nhanvien-012", "role": "director"}).status_code == 422
    headers = login(client)
    assert (
        client.post(
            "/api/leave",
            headers=headers,
            json={"message": "hello", "identity": {"role": "director"}},
        ).status_code
        == 422
    )


def test_no_session_cannot_access_business_routes(client):
    assert client.get("/api/approvals").status_code == 401
    assert client.post("/api/leave", json={"message": "hello"}).status_code == 401


def test_cookie_csrf_and_origin_protection(client):
    response = client.post("/api/login", json={"code": "nhanvien-012"})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.post("/api/leave", json={"message": "hello"}).status_code == 403
    assert (
        client.post(
            "/api/login",
            json={"code": "quanly-q1"},
            headers={"Origin": "https://attacker.example"},
        ).status_code
        == 403
    )
    headers = {
        "X-CSRF-Token": response.json()["csrf_token"],
        "Origin": "http://testserver",
    }
    assert client.post("/api/leave", headers=headers, json={"message": "hello"}).status_code == 200


def test_wrong_approver_and_staff_attendance_are_forbidden(client):
    headers = login(client)
    assert (
        client.post(
            "/api/approvals/apr_demo/decision",
            headers=headers,
            json={"decision": "approved"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/attendance",
            headers=headers,
            json={"branch": "q1", "date_from": "2026-11-02", "date_to": "2026-11-09"},
        ).status_code
        == 403
    )
    headers = login(client, "quanly-q1")
    assert (
        client.post(
            "/api/approvals/apr_demo/decision",
            headers=headers,
            json={"decision": "rejected"},
        ).status_code
        == 200
    )


def test_request_dates_and_invalid_decision_are_rejected(client):
    headers = login(client)
    assert (
        client.post(
            "/api/leave",
            headers=headers,
            json={"message": "hello", "submitted_at": "2026-10-31T09:00:00"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/attendance",
            headers=headers,
            json={"branch": "q1", "date_from": "2026-02-30", "date_to": "2026-11-09"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/attendance",
            headers=headers,
            json={"branch": "q1", "date_from": "2026-11-10", "date_to": "2026-11-09"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/approvals/apr_demo/decision",
            headers=headers,
            json={"decision": "admin"},
        ).status_code
        == 422
    )


def test_login_rotates_session_and_logout_invalidates(client):
    headers = login(client)
    old_cookie = client.cookies.get("gomoc_demo_session")
    headers = login(client, "quanly-q1")
    assert old_cookie not in client.app.state.sessions
    assert client.get("/api/me").json()["identity"]["user_id"] == "emp_011"
    assert client.post("/api/logout", headers=headers).status_code == 200
    assert client.get("/api/me").status_code == 401


def test_public_hostname_is_not_supported(client):
    assert client.get("/", headers={"Host": "demo.example"}).status_code == 403


def test_real_workflow_web_pending_approval_and_manager_decision(tmp_path):
    application = create_app(tmp_path, FIXTURES, db_dir=tmp_path / "company")
    with TestClient(application) as client:
        headers = login(client)
        response = client.post(
            "/api/leave",
            headers=headers,
            json={
                "message": "Cho em nghỉ phép năm ngày 02/11/2026.",
                "submitted_at": "2026-10-31T09:00:00+07:00",
                "request_approval": True,
            },
        )
        assert response.status_code == 200, response.text
        proposal = response.json()
        assert proposal["status"] == "waiting_approval"
        repository = application.state.workflow.repository
        with repository.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0
        approval_id = proposal["approval_id"]
        assert (
            client.post(
                f"/api/approvals/{approval_id}/decision",
                headers=headers,
                json={"decision": "approved"},
            ).status_code
            == 403
        )
        headers = login(client, "quanly-q1")
        queue = client.get("/api/approvals").json()
        assert any(a["approval_id"] == approval_id for a in queue)
        before = len(audit.query(limit=10000))
        response = client.post(
            f"/api/approvals/{approval_id}/decision",
            headers=headers,
            json={"decision": "approved", "note": "Đồng ý"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["output"]["update_result"]["applied"] is True
        new_rows = audit.query(limit=10000)[before:]
        assert new_rows, "duyệt phiếu phải để lại dòng audit"
        assert {audit.record_via(r) for r in new_rows} == {"manual"}  # người bấm Duyệt, không phải trợ lý
        assert (
            client.post(
                f"/api/approvals/{approval_id}/decision",
                headers=headers,
                json={"decision": "approved"},
            ).status_code
            == 200
        )
        with repository.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 1


def test_real_workflow_web_rejection_does_not_update_hr(tmp_path):
    application = create_app(tmp_path, FIXTURES, db_dir=tmp_path / "company")
    with TestClient(application) as client:
        headers = login(client)
        proposal = client.post(
            "/api/leave",
            headers=headers,
            json={
                "message": "Cho em nghỉ phép năm ngày 02/11/2026.",
                "submitted_at": "2026-10-31T09:00:00+07:00",
                "request_approval": True,
            },
        ).json()
        headers = login(client, "quanly-q1")
        response = client.post(
            f"/api/approvals/{proposal['approval_id']}/decision",
            headers=headers,
            json={"decision": "rejected", "note": "Chưa phù hợp lịch ca"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["output"]["approval_status"] == "rejected"
        with application.state.workflow.repository.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0


def test_real_workflow_web_hr_attendance_report(tmp_path):
    application = create_app(tmp_path, FIXTURES, db_dir=tmp_path / "company")
    with TestClient(application) as client:
        headers = login(client, "nhansu")
        response = client.post(
            "/api/attendance",
            headers=headers,
            json={"branch": "q1", "date_from": "2026-11-02", "date_to": "2026-11-09"},
        )
        assert response.status_code == 200, response.text
        anomalies = response.json()["output"]["anomalies"]
        assert len(anomalies) == 12
        assert {a["type"] for a in anomalies} == {
            "late",
            "missing_check_out",
            "excess_overtime",
        }


def test_leave_forwards_structured_form_fields_and_rejects_invalid_values(client):
    headers = login(client)
    ok = client.post(
        "/api/leave",
        headers=headers,
        json={
            "message": "Em xin nghỉ vì việc gia đình.",
            "submitted_at": "2026-12-18T09:00:00+07:00",
            "date_from": "2026-12-31",
            "date_to": "2026-12-31",
            "leave_type": "unpaid",
            "session": "morning",
        },
    )
    assert ok.status_code == 200, ok.text
    _, message, _, kwargs = client.app.state.workflow.calls[-1]
    assert message == "Em xin nghỉ vì việc gia đình."
    assert kwargs["form"] == {
        "date_from": "2026-12-31",
        "date_to": "2026-12-31",
        "leave_type": "unpaid",
        "session": "morning",
    }

    bad_date = client.post(
        "/api/leave",
        headers=headers,
        json={"message": "Em xin nghỉ", "date_from": "31/12/2026"},
    )
    assert bad_date.status_code == 422

    bad_type = client.post(
        "/api/leave",
        headers=headers,
        json={"message": "Em xin nghỉ", "leave_type": "sick"},
    )
    assert bad_type.status_code == 422


def test_real_workflow_leave_form_fields_override_conflicting_message(tmp_path):
    application = create_app(tmp_path, FIXTURES, db_dir=tmp_path / "company")
    with TestClient(application) as client:
        headers = login(client, "nhanvien-014")
        response = client.post(
            "/api/leave",
            headers=headers,
            json={
                "message": "Em xin nghỉ phép năm cả ngày 25/12/2026 vì việc gia đình.",
                "submitted_at": "2026-12-18T09:00:00+07:00",
                "date_from": "2026-12-31",
                "date_to": "2026-12-31",
                "leave_type": "annual",
                "session": "full_day",
            },
        )
        assert response.status_code == 200, response.text
        out = response.json()["output"]
        assert out["date_from"] == "2026-12-31"
        assert out["date_to"] == "2026-12-31"
        assert out["leave_type"] == "annual"
        assert out["session"] == "full_day"
        assert out["recommendation"] == "recommend_approve"
