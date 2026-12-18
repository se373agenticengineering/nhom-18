"""Thông báo suy ra khi đọc: đúng người nhận, nguồn lỗi bị cô lập, trạng thái đã đọc theo từng người."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.approvals import ApprovalService
from opsagent.core.schemas import Identity, now_vn
from opsagent.notifications import MAX_ITEMS, NotificationFeed
from opsagent.stock_transfers import StockTransfers
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[1]
SKU = "milk_dongxanh_1l"


def ident(uid, role, branch, department="ops"):
    return Identity(user_id=uid, role=role, branch=branch, department=department, channel="web", channel_user_id=uid)


MANAGER = ident("emp_011", "manager", "q1")
WAREHOUSE = ident("emp_010", "staff", "kho_go_vap")
DRIVER = ident("emp_driver_001", "driver", "kho_go_vap")
APPROVER = ident("emp_009", "manager", "kho_go_vap")
CS_STAFF = ident("emp_008", "staff", "hq", "cs")


@pytest.fixture
def db(tmp_path):
    seed(output=tmp_path)
    with closing(sqlite3.connect(tmp_path / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=200 WHERE sku=? AND branch='kho_go_vap'", (SKU,))
        conn.execute("UPDATE stocks SET quantity=50 WHERE sku=? AND branch='q1'", (SKU,))
        conn.commit()
    return tmp_path


def kinds(items, prefix=""):
    return {i["id"] for i in items if i["id"].startswith(prefix)}


def decide(db, row, decision):
    ApprovalService(approvals_db=db / "approvals.db", audit_path=db / "audit.jsonl").decide(
        APPROVER, row["approval_id"], decision
    )


def test_approval_pending_for_approver_then_result_for_requester(db):
    feed = NotificationFeed(db)
    row = StockTransfers(db, audit_path=db / "audit.jsonl").create(MANAGER, "r1", SKU, "q1", 5)
    pending = f"approval:{row['approval_id']}:pending"
    assert pending in kinds(feed.list(APPROVER))
    assert kinds(feed.list(MANAGER), "approval:" + row["approval_id"]) == set()  # người gửi chưa có kết quả
    assert kinds(feed.list(WAREHOUSE), "approval:" + row["approval_id"]) == set()

    decide(db, row, "approved")
    assert f"approval:{row['approval_id']}:approved" in kinds(feed.list(MANAGER))
    assert kinds(feed.list(APPROVER), "approval:" + row["approval_id"]) == set()  # hết chờ duyệt


def test_rejected_request_notifies_requester(db):
    feed = NotificationFeed(db)
    row = StockTransfers(db, audit_path=db / "audit.jsonl").create(MANAGER, "r1", SKU, "q1", 5)
    decide(db, row, "rejected")
    item = next(i for i in feed.list(MANAGER) if i["id"] == f"approval:{row['approval_id']}:rejected")
    assert item["href"] == "/approvals" and "từ chối" in item["title"]


def test_transfer_notifications_reach_only_the_right_people(db):
    feed = NotificationFeed(db)
    service = StockTransfers(db, audit_path=db / "audit.jsonl")
    row = service.create(MANAGER, "r1", SKU, "q1", 5)
    decide(db, row, "approved")
    rid = row["request_id"]
    assert kinds(feed.list(DRIVER), "transfer:") == set()

    assigned = service.transition(WAREHOUSE, rid, "handover", driver_user_id=DRIVER.user_id)
    mine = kinds(feed.list(DRIVER), "transfer:")
    assert mine == {f"transfer:{rid}:assigned:{assigned['assignment_id']}"}
    other_driver = ident("emp_driver_002", "driver", "kho_go_vap")
    assert feed.list(other_driver) == []
    assert kinds(feed.list(MANAGER), "transfer:") == set()

    service.transition(DRIVER, rid, "pickup", assignment_id=assigned["assignment_id"])
    assert kinds(feed.list(DRIVER), "transfer:") == set()  # đã nhận hàng, không còn "được giao"
    service.transition(DRIVER, rid, "deliver")
    assert kinds(feed.list(MANAGER), "transfer:") == {f"transfer:{rid}:delivered"}
    assert kinds(feed.list(ident("emp_q3", "manager", "q3")), "transfer:") == set()
    assert kinds(feed.list(DRIVER), "transfer:") == set()


def case(case_id, status, deadline):
    return SimpleNamespace(
        case_id=case_id, status=status, response_deadline=deadline.isoformat(), customer={"name": "Khách A"}
    )


def test_cs_due_soon_and_overdue_only_for_cs(db):
    now = now_vn()
    cases = [
        case("c_far", "open", now + timedelta(hours=5)),
        case("c_soon", "open", now + timedelta(minutes=90)),
        case("c_late", "waiting_customer", now - timedelta(hours=1)),
        case("c_done", "resolved", now - timedelta(hours=1)),
    ]
    feed = NotificationFeed(db, cs_cases=lambda: cases)
    got = feed.list(CS_STAFF)
    assert kinds(got, "cs:") == {"cs:c_soon:due_soon", "cs:c_late:overdue"}
    assert all(i["href"] == "/cs" for i in got)
    assert kinds(feed.list(MANAGER), "cs:") == set()


def test_reports_only_for_recipient(db):
    now = now_vn().isoformat()
    inbox = {"emp_011": [{"id": 7, "text": "Báo cáo  tồn kho\nsáng", "created_at": now}]}
    feed = NotificationFeed(db, reports=lambda uid: inbox.get(uid, []))
    item = next(i for i in feed.list(MANAGER) if i["id"] == "report:7")
    assert item["body"] == "Báo cáo tồn kho sáng" and item["href"] == "/jobs"
    assert kinds(feed.list(WAREHOUSE), "report:") == set()


def test_failing_source_is_skipped_not_fatal(db, caplog):
    class Broken:
        def list_approvals(self, *_a, **_k):
            raise RuntimeError("hỏng")

    now = now_vn().isoformat()
    feed = NotificationFeed(db, approvals=Broken(), reports=lambda uid: [{"id": 1, "text": "ok", "created_at": now}])
    assert kinds(feed.list(MANAGER)) == {"report:1"}
    assert "Nguồn thông báo approvals lỗi" in caplog.text


def test_window_and_cap(db):
    now = now_vn()
    rows = [{"id": i, "text": "x", "created_at": (now - timedelta(minutes=i)).isoformat()} for i in range(1, 70)]
    rows.append({"id": 999, "text": "cũ", "created_at": (now - timedelta(days=15)).isoformat()})
    items = NotificationFeed(db, reports=lambda _u: rows).list(MANAGER)
    assert len(items) == MAX_ITEMS
    assert "report:999" not in kinds(items)
    assert items[0]["id"] == "report:1"  # mới nhất lên đầu


def test_read_marks_are_per_user_and_only_for_own_items(db):
    now = now_vn().isoformat()
    shared = [{"id": 1, "text": "a", "created_at": now}, {"id": 2, "text": "b", "created_at": now}]
    feed = NotificationFeed(db, reports=lambda _u: shared)
    assert feed.mark_read(MANAGER, ["report:1", "report:khong-co"]) == 1
    assert {i["id"]: i["read"] for i in feed.list(MANAGER)} == {"report:1": True, "report:2": False}
    assert all(not i["read"] for i in feed.list(WAREHOUSE))  # người khác không bị ảnh hưởng
    assert feed.mark_read(MANAGER, all_=True) == 2
    assert all(i["read"] for i in feed.list(MANAGER))
    assert feed.mark_read(MANAGER, ["report:1"]) == 1  # bấm lặp không lỗi
    with closing(sqlite3.connect(db / "notifications.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM notification_reads WHERE user_id='emp_011'").fetchone()[0] == 2


class _FakeWorkflow:
    def __init__(self, *_a, **_kw):
        pass

    def approvals(self, _identity):
        return []

    def close(self):
        pass


class _FakeSchedule:
    def list_jobs(self, _ident):
        return []


def test_api_requires_login_csrf_and_valid_body(tmp_path):
    db = tmp_path / "db"
    seed(output=db)
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "tr",
        db_dir=db,
    )
    with TestClient(app, base_url="http://localhost") as anon:
        assert anon.get("/api/notifications").status_code == 401
        client = TestClient(app, base_url="http://localhost")
        login = client.post("/api/login", json={"code": "quanly-kho"}).json()
        row = StockTransfers(db).create(MANAGER, "r1", SKU, "q1", 5)
        body = client.get("/api/notifications").json()
        assert body["unread"] >= 1
        nid = f"approval:{row['approval_id']}:pending"
        assert nid in {i["id"] for i in body["items"]}

        assert client.post("/api/notifications/read", json={"ids": [nid]}).status_code == 403  # thiếu CSRF
        client.headers["x-csrf-token"] = login["csrf_token"]
        assert client.post("/api/notifications/read", json={}).status_code == 422
        assert client.post("/api/notifications/read", json={"ids": [nid], "all": True}).status_code == 422
        assert client.post("/api/notifications/read", json={"ids": [nid], "x": 1}).status_code == 422
        assert client.post("/api/notifications/read", json={"ids": [nid]}).json() == {"marked": 1}
        after = client.get("/api/notifications").json()
        assert next(i for i in after["items"] if i["id"] == nid)["read"] is True
        assert after["unread"] == body["unread"] - 1
        assert client.post("/api/notifications/read", json={"all": True}).json()["marked"] >= 0
        assert client.get("/api/notifications").json()["unread"] == 0
