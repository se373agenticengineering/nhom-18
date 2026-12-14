"""Kiểm thử vòng đời tài khoản nhân viên trên Workspace."""

import sqlite3

from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from scripts.seed import seed


def _make_app(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    app = create_app(tmp_path / "workflow", db_dir=company_dir, schedule_factory=lambda _: None, enable_scheduler=False)
    return app, company_dir


def _login(client, code, password=None):
    payload = {"code": code} if password is None else {"code": code, "password": password}
    res = client.post("/api/login", json=payload)
    assert res.status_code == 200, res.text
    return {"X-CSRF-Token": res.json()["csrf_token"]}


def test_employee_account_lifecycle(tmp_path, monkeypatch):
    app, company_dir = _make_app(tmp_path, monkeypatch)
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
    with TestClient(app) as hr, TestClient(app) as director, TestClient(app) as staff:
        headers = _login(hr, "nhansu")
        assert hr.post(endpoint, json=form).status_code == 403
        created = hr.post(endpoint, json=form, headers=headers)
        assert created.status_code == 201, created.text
        created_body = created.json()
        assert created_body["status"] == "pending_approval"
        approval_id = created_body["approval_id"]

        # Trước khi giám đốc duyệt: không lộ mật khẩu, chưa kích hoạt tài khoản và chưa đăng nhập được.
        assert original_password not in hr.get(endpoint).text
        assert original_password not in staff.get(accounts).text
        assert not any(card["code"] == form["username"] for card in staff.get(accounts).json())
        assert (
            staff.post("/api/login", json={"code": form["username"], "password": original_password}).status_code == 401
        )
        # Quản lý HR không được tự duyệt yêu cầu tạo nhân viên của mình.
        decision_url = f"/api/assistant/approvals/{approval_id}/decision"
        assert hr.post(decision_url, json={"decision": "approved"}, headers=headers).status_code == 403

        # Giám đốc duyệt phiếu -> hồ sơ và tài khoản mới được kích hoạt.
        director_headers = _login(director, "giamdoc")
        approved = director.post(decision_url, json={"decision": "approved"}, headers=director_headers)
        assert approved.status_code == 200, approved.text
        employee_id = approved.json()["approval"]["employee_id"]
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


def test_rejected_employee_request_never_activates_and_releases_username(tmp_path, monkeypatch):
    app, _company_dir = _make_app(tmp_path, monkeypatch)
    form = {
        "name": "Nhân Viên Bị Từ Chối",
        "department": "ops",
        "role": "staff",
        "branch": "q3",
        "joined_date": "2026-12-12",
        "username": "nhanvien-reject",
        "password": "demo-staff-123",
    }
    with TestClient(app) as hr, TestClient(app) as director, TestClient(app) as staff:
        hr_headers = _login(hr, "nhansu")
        created = hr.post("/api/hr/employees", json=form, headers=hr_headers)
        assert created.status_code == 201
        approval_id = created.json()["approval_id"]

        # Tên đăng nhập đang chờ duyệt không cho trùng.
        dup = hr.post("/api/hr/employees", json=form | {"name": "Người Khác"}, headers=hr_headers)
        assert dup.status_code == 409

        director_headers = _login(director, "giamdoc")
        rejected = director.post(
            f"/api/assistant/approvals/{approval_id}/decision",
            json={"decision": "rejected", "note": "Chưa đúng đợt tuyển"},
            headers=director_headers,
        )
        assert rejected.status_code == 200
        assert (
            staff.post("/api/login", json={"code": form["username"], "password": form["password"]}).status_code == 401
        )
        # Sau khi bị từ chối, tên đăng nhập được giải phóng để dùng lại.
        recreated = hr.post("/api/hr/employees", json=form, headers=hr_headers)
        assert recreated.status_code == 201


def test_deactivate_or_demote_manager_blocked_when_reports_or_approvals_exist(tmp_path, monkeypatch):
    app, company_dir = _make_app(tmp_path, monkeypatch)
    endpoint = "/api/hr/employees"
    with TestClient(app) as hr, TestClient(app) as director:
        hr_headers = _login(hr, "nhansu")
        director_headers = _login(director, "giamdoc")

        # emp_011 là quản lý Quận 1 đang có nhân viên trực thuộc -> chặn vô hiệu hóa và hạ vai trò.
        blocked_delete = hr.delete(f"{endpoint}/emp_011", headers=hr_headers)
        assert blocked_delete.status_code == 409
        assert "nhân viên trực thuộc" in blocked_delete.json()["detail"]

        emp_011 = next(e for e in hr.get(endpoint).json() if e["employee_id"] == "emp_011")
        blocked_demote = hr.put(
            f"{endpoint}/emp_011",
            json={
                "name": emp_011["name"],
                "department": emp_011["department"],
                "role": "staff",
                "branch": emp_011["branch"],
                "joined_date": emp_011["joined_date"],
                "username": emp_011["username"],
            },
            headers=hr_headers,
        )
        assert blocked_demote.status_code == 409

        # Tạo quản lý mới (giám đốc tạo trực tiếp), không có cấp dưới nhưng có phiếu chờ duyệt trong approvals.db.
        created = director.post(
            endpoint,
            json={
                "name": "Quản Lý Bàn Giao",
                "department": "ops",
                "role": "manager",
                "branch": "q3",
                "joined_date": "2026-12-12",
                "username": "ql-bangiao",
                "password": "manager-pass-123",
            },
            headers=director_headers,
        )
        assert created.status_code == 201, created.text
        manager_id = created.json()["employee_id"]

        with sqlite3.connect(company_dir / "approvals.db") as db, db:
            db.execute(
                """INSERT INTO approvals
                   (approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    "apr_handover_test",
                    "run_handover_test",
                    "stock_request",
                    "Phiếu test bàn giao",
                    "{}",
                    "emp_012",
                    manager_id,
                    "pending_approval",
                    "2026-12-14T00:00:00+07:00",
                ),
            )

        blocked_pending = hr.delete(f"{endpoint}/{manager_id}", headers=hr_headers)
        assert blocked_pending.status_code == 409
        assert "phiếu chờ duyệt" in blocked_pending.json()["detail"]

        # Sau khi xử lý phiếu chờ -> cho phép vô hiệu hóa bình thường.
        with sqlite3.connect(company_dir / "approvals.db") as db, db:
            db.execute("UPDATE approvals SET status='approved' WHERE approval_id='apr_handover_test'")

        assert hr.delete(f"{endpoint}/{manager_id}", headers=hr_headers).status_code == 200


def test_approve_employee_request_rejects_demoted_manager(tmp_path, monkeypatch):
    app, company_dir = _make_app(tmp_path, monkeypatch)
    endpoint = "/api/hr/employees"
    with TestClient(app) as hr, TestClient(app) as director:
        hr_headers = _login(hr, "nhansu")
        director_headers = _login(director, "giamdoc")

        # Tạo quản lý mới chưa có cấp dưới
        mgr_res = director.post(
            endpoint,
            json={
                "name": "Quản Lý Chờ Tuyển",
                "department": "ops",
                "role": "manager",
                "branch": "q3",
                "joined_date": "2026-12-12",
                "username": "ql-chotuyen",
                "password": "manager-pass-123",
            },
            headers=director_headers,
        )
        assert mgr_res.status_code == 201, mgr_res.text
        manager_id = mgr_res.json()["employee_id"]

        # HR tạo phiếu tuyển nhân viên mới trỏ manager_id về quản lý này
        req_res = hr.post(
            endpoint,
            json={
                "name": "Nhân Viên Mới Q3",
                "department": "ops",
                "role": "staff",
                "branch": "q3",
                "joined_date": "2026-12-12",
                "manager_id": manager_id,
                "username": "nv-moi-q3",
                "password": "staff-pass-123",
            },
            headers=hr_headers,
        )
        assert req_res.status_code == 201, req_res.text
        approval_id = req_res.json()["approval_id"]

        # Hạ vai trò quản lý xuống staff (chưa có cấp dưới active nên thao tác hạ vai trò thành công)
        demote = hr.put(
            f"{endpoint}/{manager_id}",
            json={
                "name": "Quản Lý Chờ Tuyển",
                "department": "ops",
                "role": "staff",
                "branch": "q3",
                "joined_date": "2026-12-12",
                "username": "ql-chotuyen",
            },
            headers=hr_headers,
        )
        assert demote.status_code == 200, demote.text

        # Khi giám đốc duyệt phiếu, phải bị từ chối 422 vì manager_id không còn là manager
        approved = director.post(
            f"/api/assistant/approvals/{approval_id}/decision",
            json={"decision": "approved"},
            headers=director_headers,
        )
        assert approved.status_code == 422
        assert "Quản lý trực tiếp" in approved.text

    with sqlite3.connect(company_dir / "hr.db") as db:
        assert db.execute("SELECT 1 FROM employees WHERE name='Nhân Viên Mới Q3'").fetchone() is None
