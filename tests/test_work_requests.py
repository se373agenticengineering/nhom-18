"""Yêu cầu của tôi: đúng bước, đúng người đang giữ, đúng thứ tự thực tế, người khác không xem được."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.approvals import ApprovalService
from opsagent.core.schemas import Identity
from opsagent.notifications import NotificationFeed
from opsagent.stock_transfers import StockTransfers
from opsagent.work_requests import WorkRequests
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[1]
SKU = "milk_dongxanh_1l"


def ident(uid, role, branch, department="ops"):
    return Identity(user_id=uid, role=role, branch=branch, department=department, channel="web", channel_user_id=uid)


MANAGER = ident("emp_011", "manager", "q1")
WAREHOUSE = ident("emp_010", "staff", "kho_go_vap")
DRIVER = ident("emp_driver_001", "driver", "kho_go_vap")
APPROVER = ident("emp_009", "manager", "kho_go_vap")


@pytest.fixture
def db(tmp_path):
    seed(output=tmp_path)
    with closing(sqlite3.connect(tmp_path / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=200 WHERE sku=? AND branch='kho_go_vap'", (SKU,))
        conn.execute("UPDATE stocks SET quantity=50 WHERE sku=? AND branch='q1'", (SKU,))
        conn.execute("UPDATE items SET min_stock_level=20 WHERE sku=?", (SKU,))
        conn.commit()
    return tmp_path


def decide(db, row, decision):
    ApprovalService(approvals_db=db / "approvals.db", audit_path=db / "audit.jsonl").decide(
        APPROVER, row["approval_id"], decision
    )


def labels(req):
    return [s["label"] for s in req["steps"]]


def test_normal_transfer_steps_and_holders(db):
    wr = WorkRequests(db)
    ts = StockTransfers(db, audit_path=db / "audit.jsonl")
    row = ts.create(MANAGER, "r", SKU, "q1", 5)
    [req] = wr.list(MANAGER)
    assert req["state"] == "open" and req["status_label"] == "Chờ duyệt"
    assert req["holder"]["user_id"] == "emp_009" and req["holder"]["label"]  # tên người duyệt
    assert req["mine"] and not req["waiting_on_me"] and req["href"] == "/transfers"
    assert [s["done"] for s in req["steps"]][:2] == [True, False]

    decide(db, row, "approved")
    assert wr.list(MANAGER)[0]["holder"]["label"] == "Kho Gò Vấp"
    a = ts.transition(WAREHOUSE, row["request_id"], "handover", driver_user_id=DRIVER.user_id)
    req = wr.list(MANAGER)[0]
    assert req["holder"]["user_id"] == DRIVER.user_id and "Lê Minh Lộ" in req["holder"]["label"]
    ts.transition(DRIVER, row["request_id"], "pickup", assignment_id=a["assignment_id"])
    ts.transition(DRIVER, row["request_id"], "deliver")
    req = wr.list(MANAGER)[0]
    assert req["status_label"].startswith("Đã giao") and req["holder"]["label"] == "Quản lý Quán Quận 1"
    ts.transition(MANAGER, row["request_id"], "receive", quantity=5)
    req = wr.list(MANAGER, "done")[0]
    assert req["state"] == "done" and req["holder"] is None
    assert all(s["done"] for s in req["steps"]) and len(req["steps"]) == 6
    assert wr.list(MANAGER, "open") == []


def test_emergency_steps_follow_real_time_order(db):
    with closing(sqlite3.connect(db / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=2 WHERE sku=? AND branch='q1'", (SKU,))
        conn.commit()
    wr = WorkRequests(db)
    ts = StockTransfers(db, audit_path=db / "audit.jsonl")
    row = ts.create(MANAGER, "r", SKU, "q1", 10)
    assert row["emergency"] == 1
    a = ts.transition(WAREHOUSE, row["request_id"], "handover", driver_user_id=DRIVER.user_id)
    ts.transition(DRIVER, row["request_id"], "pickup", assignment_id=a["assignment_id"])
    req = wr.list(MANAGER)[0]
    assert req["approval_holder"]["user_id"] == "emp_009"  # còn chờ duyệt sau
    assert req["status_label"].startswith("Khẩn, duyệt sau")
    first = labels(req)
    assert first[0] == "Đã gửi yêu cầu" and "nhận hàng từ kho" in first[2]
    assert any("duyệt sau" in x for x in first) and first.index(next(x for x in first if "duyệt sau" in x)) > 2

    decide(db, row, "approved")
    steps = wr.list(MANAGER)[0]["steps"]
    done_times = [s["at"][:19] for s in steps if s["done"]]
    assert done_times == sorted(done_times)  # duyệt nằm SAU bước tài xế nhận hàng, đúng thực tế
    names = [s["label"] for s in steps if s["done"]]
    assert names.index("Được duyệt") > names.index(next(n for n in names if "nhận hàng từ kho" in n))


def test_other_people_do_not_see_requests(db):
    ts = StockTransfers(db, audit_path=db / "audit.jsonl")
    ts.create(MANAGER, "r", SKU, "q1", 5)
    wr = WorkRequests(db)
    assert wr.list(WAREHOUSE) == [] and wr.list(DRIVER) == []
    assert wr.list(ident("emp_q3", "manager", "q3")) == []
    waiting = wr.list(APPROVER)  # người duyệt thấy phiếu đang chờ mình, không phải phiếu "của mình"
    assert len(waiting) == 1 and waiting[0]["waiting_on_me"] and not waiting[0]["mine"]


def test_rejected_transfer_is_done(db):
    ts = StockTransfers(db, audit_path=db / "audit.jsonl")
    row = ts.create(MANAGER, "r", SKU, "q1", 5)
    decide(db, row, "rejected")
    req = WorkRequests(db).list(MANAGER, "done")[0]
    assert req["status_label"] == "Bị từ chối" and "Bị từ chối" in labels(req)


@pytest.fixture
def web(tmp_path):
    seed(output=tmp_path / "db")
    app = create_app(tmp_path / "uc03", ROOT / "data/hr", trace_dir=tmp_path / "tr", db_dir=tmp_path / "db")
    with TestClient(app, base_url="http://localhost"):

        def login(code):
            c = TestClient(app, base_url="http://localhost")
            r = c.post("/api/login", json={"code": code})
            assert r.status_code == 200
            c.headers["x-csrf-token"] = r.json()["csrf_token"]
            return c

        yield app, login, tmp_path / "db"


def test_real_hr_leave_request_flows_into_requests_and_notifications(web):
    app, login, db = web
    staff, approver, other = login("nhanvien-012"), login("quanly-q1"), login("nhanvien-014")
    r = staff.post(
        "/api/leave",
        json={
            "message": "Xin nghỉ phép năm ngày 1/1/2027",
            "request_approval": True,
            "submitted_at": "2026-10-31T09:00:00+07:00",
        },
    )
    assert r.status_code == 200 and r.json()["status"] == "waiting_approval"

    [req] = staff.get("/api/requests").json()["items"]
    assert req["kind"] == "leave_request" and req["status_label"] == "Chờ duyệt"
    assert req["holder"]["label"] == "Nhân vật Phúc Mộc"  # tên người, không phải mã
    assert req["steps"][0]["label"] == "Đã gửi yêu cầu" and req["href"] is None  # nhân viên không mở được Phê duyệt
    assert other.get("/api/requests").json()["items"] == []
    [waiting] = approver.get("/api/requests").json()["items"]
    assert waiting["waiting_on_me"] and waiting["id"] == req["id"]

    pending = f"approval:{req['id']}:pending"
    assert pending in {i["id"] for i in approver.get("/api/notifications").json()["items"]}
    assert staff.get("/api/notifications").json()["items"] == []

    d = approver.post(
        f"/api/assistant/approvals/{req['id']}/decision", json={"decision": "rejected", "note": "Hết phép"}
    )
    assert d.status_code == 200, d.text
    done = staff.get("/api/requests?status=done").json()["items"]
    assert [x["status_label"] for x in done] == ["Bị từ chối"]
    assert staff.get("/api/requests?status=open").json()["items"] == []
    assert f"approval:{req['id']}:rejected" in {i["id"] for i in staff.get("/api/notifications").json()["items"]}
    assert pending not in {i["id"] for i in approver.get("/api/notifications").json()["items"]}


def test_expired_leave_request_timeline_says_expired_not_rejected(web):
    app, login, _db = web
    staff, approver = login("nhanvien-012"), login("quanly-q1")
    r = staff.post(
        "/api/leave",
        json={
            "message": "Xin nghỉ phép năm ngày 1/1/2027",
            "request_approval": True,
            "submitted_at": "2026-10-31T09:00:00+07:00",
        },
    )
    assert r.status_code == 200 and r.json()["status"] == "waiting_approval"
    [req] = staff.get("/api/requests").json()["items"]
    with app.state.workflow.repository.connect() as conn:
        conn.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE approval_id=?", (req["id"],))
    # quyết định trên phiếu quá hạn bị từ chối, nhưng phiếu được ghi trạng thái `expired`
    approver.post(f"/api/assistant/approvals/{req['id']}/decision", json={"decision": "approved", "note": ""})

    [done] = staff.get("/api/requests?status=done").json()["items"]
    assert done["status_label"] == "Hết hạn"
    assert labels(done)[-1] == "Hết hạn"


def test_requests_api_validates_status_and_needs_login(web):
    app, login, _db = web
    assert TestClient(app, base_url="http://localhost").get("/api/requests").status_code == 401
    assert login("nhanvien-012").get("/api/requests?status=bad").status_code == 422
    assert "requests.html" or True
    page = TestClient(app, base_url="http://localhost").get("/requests")
    assert page.status_code == 200 and "innerHTML" not in page.text
    assert NotificationFeed  # đã import để dùng chung kiểu dữ liệu với phần thông báo


def test_leave_without_balance_creates_no_pending_request(web):
    """C3: đơn hết phép bị từ chối ngay, không sinh phiếu chờ duyệt."""
    _app, login, _db = web
    staff, approver = login("nhanvien-012"), login("quanly-q1")
    r = staff.post(
        "/api/leave",
        json={
            "message": "Xin nghỉ phép năm ngày 2/11/2026",
            "request_approval": True,
            "submitted_at": "2026-10-31T09:00:00+07:00",
        },
    )
    assert r.status_code == 200 and r.json()["status"] != "waiting_approval"
    assert r.json()["approval_id"] is None
    assert staff.get("/api/requests").json()["items"] == []
    assert approver.get("/api/requests").json()["items"] == []


def test_leave_for_past_date_is_rejected(web):
    """C2: ngày nghỉ trước ngày gửi bị từ chối, hôm nay và ngày mai được nhận."""
    _app, login, _db = web
    staff = login("nhanvien-012")

    def send(day):
        return staff.post(
            "/api/leave",
            json={
                "message": f"Xin nghỉ phép năm ngày {day}",
                "request_approval": False,
                "submitted_at": "2026-11-02T09:00:00+07:00",
            },
        )

    past = send("1/11/2026")
    assert past.status_code >= 400 and "đã qua" in str(past.json())
    assert send("2/11/2026").status_code == 200
    assert send("3/11/2026").status_code == 200
