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
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    with sqlite3.connect(company_dir / "hr.db") as cdb, cdb:
        cdb.execute("UPDATE leave_balance SET annual_leave_remaining=5 WHERE employee_id='emp_012' AND year=2026")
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
    with TestClient(app) as hr, TestClient(app) as staff, TestClient(app) as director:
        session = hr.post("/api/login", json={"code": "nhansu"})
        assert session.status_code == 200
        headers = {"X-CSRF-Token": session.json()["csrf_token"]}
        dir_session = director.post("/api/login", json={"code": "giamdoc"})
        assert dir_session.status_code == 200
        dir_headers = {"X-CSRF-Token": dir_session.json()["csrf_token"]}

        assert hr.post(endpoint, json=form).status_code == 403
        created = hr.post(endpoint, json=form, headers=headers)
        assert created.status_code == 201, created.text
        created_data = created.json()
        assert created_data["status"] == "pending_approval"
        request_id = created_data["request_id"]
        with sqlite3.connect(tmp_path / "workflow" / "hr.db") as db:
            assert db.execute(
                "SELECT username FROM pending_employee_accounts WHERE request_id=?", (request_id,)
            ).fetchone() == (form["username"],)

        # Trước khi giám đốc duyệt: chưa có nhân viên và tài khoản chưa đăng nhập được
        assert "employee_id" not in created_data
        assert not any(card["code"] == form["username"] for card in staff.get(accounts).json())
        assert (
            staff.post("/api/login", json={"code": form["username"], "password": original_password}).status_code == 401
        )
        assert not any(emp["name"] == form["name"] for emp in hr.get(endpoint).json())

        # Quản lý nhân sự không tự duyệt được; giám đốc thấy phiếu và phê duyệt
        denied_approve = hr.post(
            f"/api/approvals/{request_id}/decision",
            json={"decision": "approved", "note": "self"},
            headers=headers,
        )
        assert denied_approve.status_code == 403
        assert any(item["approval_id"] == request_id for item in director.get("/api/approvals").json())
        approved = director.post(
            f"/api/approvals/{request_id}/decision",
            json={"decision": "approved", "note": "Đồng ý"},
            headers=dir_headers,
        )
        assert approved.status_code == 200, approved.text
        employee_id = approved.json()["output"]["employee_id"]
        with sqlite3.connect(tmp_path / "workflow" / "hr.db") as db:
            assert (
                db.execute("SELECT 1 FROM pending_employee_accounts WHERE request_id=?", (request_id,)).fetchone()
                is None
            )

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

        # Phiếu bị từ chối không tạo nhân viên hay tài khoản đăng nhập
        rejected_form = form | {"name": "Ứng Viên Từ Chối", "username": "rejected-test"}
        rej_req = hr.post(endpoint, json=rejected_form, headers=headers)
        assert rej_req.status_code == 201
        rej_id = rej_req.json()["request_id"]
        assert (
            director.post(
                f"/api/approvals/{rej_id}/decision",
                json={"decision": "rejected", "note": "Chưa đạt"},
                headers=dir_headers,
            ).status_code
            == 200
        )
        assert (
            staff.post("/api/login", json={"code": "rejected-test", "password": original_password}).status_code == 401
        )
        assert not any(emp["name"] == "Ứng Viên Từ Chối" for emp in hr.get(endpoint).json())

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


def test_demoting_manager_hands_over_subordinates_and_pending_approvals(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    # Cấp sẵn 5 ngày phép đồng bộ ở company_db để emp_012 gửi đơn chờ emp_011 duyệt
    with sqlite3.connect(company_dir / "hr.db") as cdb:
        cdb.execute(
            "UPDATE leave_balance SET annual_leave_used=7, annual_leave_remaining=5 "
            "WHERE employee_id='emp_012' AND year=2026"
        )
        cdb.commit()
    app = create_app(tmp_path / "workflow", db_dir=company_dir, schedule_factory=lambda _: None, enable_scheduler=False)

    with TestClient(app) as hr, TestClient(app) as staff, TestClient(app) as old_mgr, TestClient(app) as successor:
        hr_sess = hr.post("/api/login", json={"code": "nhansu"})
        hr_hdr = {"X-CSRF-Token": hr_sess.json()["csrf_token"]}
        staff_sess = staff.post("/api/login", json={"code": "nhanvien-012"})
        staff_hdr = {"X-CSRF-Token": staff_sess.json()["csrf_token"]}
        old_sess = old_mgr.post("/api/login", json={"code": "quanly-q1"})
        old_hdr = {"X-CSRF-Token": old_sess.json()["csrf_token"]}

        leave_res = staff.post(
            "/api/leave",
            json={
                "message": "Em xin nghỉ phép năm ngày 02/11/2026 để giải quyết việc riêng.",
                "submitted_at": "2026-10-28T09:00:00+07:00",
                "request_approval": True,
            },
            headers=staff_hdr,
        )
        assert leave_res.status_code == 200, leave_res.text
        approval_id = leave_res.json()["approval_id"]
        queue = old_mgr.get("/api/approvals").json()
        queued_item = next(a for a in queue if a["approval_id"] == approval_id)
        assert queued_item["approver_user_id"] == "emp_011"

        emp_011 = next(e for e in hr.get("/api/hr/employees").json() if e["employee_id"] == "emp_011")
        demote = hr.put(
            "/api/hr/employees/emp_011",
            json={
                "name": emp_011["name"],
                "department": emp_011["department"],
                "role": "staff",
                "branch": emp_011["branch"],
                "joined_date": emp_011["joined_date"],
                "username": emp_011["username"] or "quanly-q1",
            },
            headers=hr_hdr,
        )
        assert demote.status_code == 200, demote.text
        body = demote.json()
        assert body["handed_over_employees"] >= 1
        assert body["handed_over_approvals"] >= 1
        successor_id = body["handed_over_to"]

        # Quản lý cũ bị thu hồi phiên hoặc bị chặn duyệt khi đăng nhập lại với vai trò staff
        assert old_mgr.post(
            f"/api/approvals/{approval_id}/decision",
            json={"decision": "approved", "note": "cố duyệt"},
            headers=old_hdr,
        ).status_code in {401, 403}
        relog = old_mgr.post("/api/login", json={"code": "quanly-q1"})
        relog_hdr = {"X-CSRF-Token": relog.json()["csrf_token"]}
        assert (
            old_mgr.post(
                f"/api/approvals/{approval_id}/decision",
                json={"decision": "approved", "note": "cố duyệt"},
                headers=relog_hdr,
            ).status_code
            == 403
        )

        # Người nhận bàn giao (mặc định là emp_001 hoặc quản lý kế nhiệm) duyệt được đơn bàn giao
        code_map = {"emp_001": "giamdoc", "emp_009": "quanly-kho", "emp_004": "ketoantruong"}
        code = code_map.get(successor_id, successor_id)
        suc_sess = successor.post("/api/login", json={"code": code})
        suc_hdr = {"X-CSRF-Token": suc_sess.json()["csrf_token"]}
        done = successor.post(
            f"/api/approvals/{approval_id}/decision",
            json={"decision": "approved", "note": "Đã nhận bàn giao và duyệt"},
            headers=suc_hdr,
        )
        assert done.status_code == 200, done.text
        assert done.json()["output"]["update_result"]["applied"] is True
        with sqlite3.connect(company_dir / "hr.db") as cdb:
            assert cdb.execute(
                "SELECT annual_leave_remaining FROM leave_balance WHERE employee_id='emp_012' AND year=2026"
            ).fetchone() == (4,)


def test_demoting_manager_blocks_non_leave_pending_approvals_in_shared_queue(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    with sqlite3.connect(company_dir / "hr.db") as cdb, cdb:
        cdb.execute("UPDATE leave_balance SET annual_leave_remaining=5 WHERE employee_id='emp_012' AND year=2026")
    app = create_app(tmp_path / "workflow", db_dir=company_dir, schedule_factory=lambda _: None, enable_scheduler=False)

    with TestClient(app) as hr:
        hr_hdr = {"X-CSRF-Token": hr.post("/api/login", json={"code": "nhansu"}).json()["csrf_token"]}
        employees = {e["employee_id"]: e for e in hr.get("/api/hr/employees").json()}

        # emp_004 (Kế toán trưởng) đang giữ phiếu payment_request (apr_01JABC999SAMPLE) -> không được bàn giao tự động
        emp_004 = employees["emp_004"]
        blocked = hr.put(
            "/api/hr/employees/emp_004",
            json={
                "name": emp_004["name"],
                "department": emp_004["department"],
                "role": "staff",
                "branch": emp_004["branch"],
                "joined_date": emp_004["joined_date"],
                "username": emp_004["username"] or "ketoantruong",
                "handover_manager_id": "emp_011",
            },
            headers=hr_hdr,
        )
        assert blocked.status_code == 409, blocked.text
        assert "payment_request" in blocked.json()["detail"]

        # Kiểm tra phiếu payment_request và vai trò của emp_004 không hề bị thay đổi
        with sqlite3.connect(company_dir / "approvals.db") as adb:
            assert adb.execute(
                "SELECT approver_user_id FROM approvals WHERE approval_id='apr_01JABC999SAMPLE'"
            ).fetchone() == ("emp_004",)
        refreshed = {e["employee_id"]: e for e in hr.get("/api/hr/employees").json()}
        assert refreshed["emp_004"]["role"] == "manager"

        # Ngược lại, emp_016 chỉ giữ phiếu leave_request (apr_leave_0001) trong approvals.db -> bàn giao bình thường
        emp_016 = employees["emp_016"]
        ok = hr.put(
            "/api/hr/employees/emp_016",
            json={
                "name": emp_016["name"],
                "department": emp_016["department"],
                "role": "staff",
                "branch": emp_016["branch"],
                "joined_date": emp_016["joined_date"],
                "username": emp_016["username"] or "",
                "handover_manager_id": "emp_001",
            },
            headers=hr_hdr,
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["handed_over_approvals"] >= 1
        with sqlite3.connect(company_dir / "approvals.db") as adb:
            assert adb.execute(
                "SELECT approver_user_id FROM approvals WHERE approval_id='apr_leave_0001'"
            ).fetchone() == ("emp_001",)


def test_legacy_context_version_leave_request_applies_after_handover_and_still_detects_balance_change(
    tmp_path, monkeypatch
):
    import json

    from opsagent.hr.repository import canonical, digest

    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("OPSAGENT_TODAY", raising=False)
    company_dir = tmp_path / "company"
    seed(output=company_dir)
    with sqlite3.connect(company_dir / "hr.db") as cdb, cdb:
        cdb.execute("UPDATE leave_balance SET annual_leave_remaining=5 WHERE employee_id='emp_012' AND year=2026")
    app = create_app(tmp_path / "workflow", db_dir=company_dir, schedule_factory=lambda _: None, enable_scheduler=False)

    with TestClient(app) as emp, TestClient(app) as hr, TestClient(app) as successor:
        emp_hdr = {"X-CSRF-Token": emp.post("/api/login", json={"code": "nhanvien-012"}).json()["csrf_token"]}
        hr_hdr = {"X-CSRF-Token": hr.post("/api/login", json={"code": "nhansu"}).json()["csrf_token"]}
        suc_hdr = {"X-CSRF-Token": successor.post("/api/login", json={"code": "giamdoc"}).json()["csrf_token"]}

        # 1. Tạo đơn nghỉ phép mới cho emp_012 (quản lý hiện tại là emp_011)
        submitted = emp.post(
            "/api/leave",
            json={
                "message": "Em xin nghỉ phép năm ngày 02/11/2026 để giải quyết việc riêng.",
                "submitted_at": "2026-10-28T09:00:00+07:00",
                "request_approval": True,
            },
            headers=emp_hdr,
        )
        assert submitted.status_code == 200, submitted.text
        approval_id = submitted.json()["approval_id"]

        # Giả lập đơn cũ (legacy) có context_version tính kèm manager_id='emp_011'
        repo = app.state.workflow.repository
        with sqlite3.connect(tmp_path / "workflow" / "hr.db") as wdb, wdb:
            raw_payload = wdb.execute("SELECT payload FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()[0]
            payload = json.loads(raw_payload)
            legacy_ctx = repo.context_version(
                payload["employee_id"], payload["date_from"], payload["date_to"], include_manager=True
            )
            payload["context_version"] = legacy_ctx
            wdb.execute(
                "UPDATE approvals SET payload=?, payload_hash=? WHERE approval_id=?",
                (canonical(payload), digest(payload), approval_id),
            )

        # 2. Hạ vai trò emp_011 và bàn giao đơn sang emp_001 (giamdoc)
        employees = {e["employee_id"]: e for e in hr.get("/api/hr/employees").json()}
        emp_011 = employees["emp_011"]
        demote = hr.put(
            "/api/hr/employees/emp_011",
            json={
                "name": emp_011["name"],
                "department": emp_011["department"],
                "role": "staff",
                "branch": emp_011["branch"],
                "joined_date": emp_011["joined_date"],
                "username": emp_011["username"],
                "handover_manager_id": "emp_001",
            },
            headers=hr_hdr,
        )
        assert demote.status_code == 200, demote.text

        # 3. Người kế nhiệm duyệt -> áp dụng thành công và trừ phép từ 5 xuống 4 ở cả 2 DB
        approved = successor.post(
            f"/api/approvals/{approval_id}/decision",
            json={"decision": "approved", "note": "Duyệt đơn cũ sau bàn giao"},
            headers=suc_hdr,
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["output"]["update_result"]["applied"] is True
        with sqlite3.connect(company_dir / "hr.db") as cdb:
            assert cdb.execute(
                "SELECT annual_leave_remaining FROM leave_balance WHERE employee_id='emp_012' AND year=2026"
            ).fetchone() == (4,)

        # 4. Kiểm tra khi số dư phép thay đổi thực sự sau bàn giao -> vẫn phải chặn 422
        second = emp.post(
            "/api/leave",
            json={
                "message": "Em xin nghỉ phép năm ngày 04/11/2026 để giải quyết việc riêng.",
                "submitted_at": "2026-10-28T09:30:00+07:00",
                "request_approval": True,
            },
            headers=emp_hdr,
        )
        assert second.status_code == 200, second.text
        second_id = second.json()["approval_id"]
        with sqlite3.connect(company_dir / "hr.db") as cdb, cdb:
            cdb.execute("UPDATE leave_balance SET annual_leave_remaining=2 WHERE employee_id='emp_012' AND year=2026")
        stale = successor.post(
            f"/api/approvals/{second_id}/decision",
            json={"decision": "approved", "note": "Thử duyệt khi số dư đổi"},
            headers=suc_hdr,
        )
        assert stale.status_code == 422


def test_approve_employee_request_rejects_demoted_manager(tmp_path, monkeypatch):
    app, company_dir = _make_app(tmp_path, monkeypatch)
    endpoint = "/api/hr/employees"
    with TestClient(app) as hr, TestClient(app) as director:
        hr_headers = _login(hr, "nhansu")
        director_headers = _login(director, "giamdoc")

        # Tạo quản lý mới chưa có cấp dưới
        mgr_res = hr.post(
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
            headers=hr_headers,
        )
        assert mgr_res.status_code == 201, mgr_res.text
        manager_request_id = mgr_res.json()["request_id"]
        manager_approved = director.post(
            f"/api/approvals/{manager_request_id}/decision",
            json={"decision": "approved"},
            headers=director_headers,
        )
        assert manager_approved.status_code == 200, manager_approved.text
        manager_id = manager_approved.json()["output"]["employee_id"]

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
        approval_id = req_res.json()["request_id"]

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
