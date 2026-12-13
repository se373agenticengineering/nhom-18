"""Kiểm thử vòng đời tài khoản nhân viên trên Workspace."""

import sqlite3

from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from scripts.seed import seed


def test_employee_account_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    app = create_app(tmp_path / "workflow", db_dir=company_dir, schedule_factory=lambda _: None, enable_scheduler=False)
    original_password = "demo-staff-123"
    new_password = "demo-staff-456"
    form = {
        "name": "Nhân Viên Kiểm Thử",
        "department": "ops",
        "role": "staff",
        "branch": "q3",
        "joined_date": "2026-12-12",
        "username": "nhanvien-test",
        "password": original_password,
    }
    endpoint = "/api/hr/employees"
    accounts = "/api/login/accounts"
    with TestClient(app) as hr, TestClient(app) as staff:
        session = hr.post("/api/login", json={"code": "nhansu"})
        assert session.status_code == 200
        headers = {"X-CSRF-Token": session.json()["csrf_token"]}
        assert hr.post(endpoint, json=form).status_code == 403
        created = hr.post(endpoint, json=form, headers=headers)
        assert created.status_code == 201, created.text
        employee_id = created.json()["employee_id"]
        url = f"{endpoint}/{employee_id}"
        assert original_password not in hr.get(endpoint).text
        assert original_password not in staff.get(accounts).text
        assert any(card["code"] == form["username"] and not card["quick"] for card in staff.get(accounts).json())
        assert staff.post("/api/login", json={"code": form["username"]}).status_code == 401
        assert (
            staff.post("/api/login", json={"code": form["username"], "password": original_password}).status_code == 200
        )
        assert staff.get(endpoint).status_code == 403
        assert hr.put(f"{endpoint}/emp_001", json=form, headers=headers).status_code == 403

        updated = form | {
            "name": "Nhân Viên Đổi Tên",
            "role": "manager",
            "username": "manager-test",
            "password": new_password,
        }
        assert hr.put(url, json=updated, headers=headers).status_code == 200
        assert staff.get("/api/me").status_code == 401
        assert (
            staff.post("/api/login", json={"code": updated["username"], "password": original_password}).status_code
            == 401
        )
        login = staff.post("/api/login", json={"code": updated["username"], "password": new_password})
        assert login.status_code == 200
        assert login.json()["identity"]["role"] == "manager"
        assert login.json()["name"] == updated["name"]
        with sqlite3.connect(company_dir / "approvals.db") as db:
            db.execute(
                """INSERT INTO approvals
                   (approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, created_at)
                   VALUES ('apr_test', 'run_test', 'payment_request', 'Test', '{}', 'emp_001', ?, '2026-12-12')""",
                (employee_id,),
            )
        blocked = hr.delete(url, headers=headers)
        assert blocked.status_code == 409
        assert "phiếu phê duyệt" in blocked.json()["detail"]
        assert staff.get("/api/me").status_code == 200
        with sqlite3.connect(company_dir / "approvals.db") as db:
            db.execute("DELETE FROM approvals WHERE approval_id='apr_test'")
        assert hr.delete(url, headers=headers).status_code == 200
        assert staff.get("/api/me").status_code == 401
        assert not any(card["code"] == updated["username"] for card in staff.get(accounts).json())

    with sqlite3.connect(company_dir / "hr.db") as db:
        assert db.execute("SELECT status FROM employees WHERE employee_id=?", (employee_id,)).fetchone() == (
            "inactive",
        )
    with sqlite3.connect(tmp_path / "workflow" / "hr.db") as db:
        digest = db.execute(
            "SELECT password_hash FROM web_employee_accounts WHERE employee_id=?", (employee_id,)
        ).fetchone()[0]
        assert new_password not in digest
