"""HTTP session boundary tests; workflow behavior has its own integration tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app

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


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, FIXTURES, workflow_factory=DemoWorkflow)
    with TestClient(app) as test_client:
        yield test_client


def login(client, code="nhanvien-012"):
    response = client.post("/api/login", json={"code": code})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_demo_home_explains_auth_and_offline_mode(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "offline" in response.text
    assert "production" in response.text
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
    assert (
        client.post(
            "/api/login", json={"code": "nhanvien-012", "role": "director"}
        ).status_code
        == 422
    )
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
    assert (
        client.post(
            "/api/leave", headers=headers, json={"message": "hello"}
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


def test_real_workflow_web_phase1_proposal_never_updates_hr(tmp_path):
    application = create_app(tmp_path, FIXTURES)
    with TestClient(application) as client:
        headers = login(client)
        response = client.post(
            "/api/leave",
            headers=headers,
            json={
                "message": "Cho em nghỉ phép năm ngày 02/11/2026.",
                "submitted_at": "2026-10-31T09:00:00+07:00",
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["output"]["recommendation"] == "recommend_approve"
        assert response.json()["approval_id"] is None
        with application.state.workflow.repository.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0
        assert client.get("/api/approvals").status_code == 404
        assert (
            client.post("/api/attendance", headers=headers, json={}).status_code == 404
        )
