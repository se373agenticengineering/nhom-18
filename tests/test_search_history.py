"""Tìm kiếm chung và lịch sử từng phiếu: quyền, bỏ dấu, ký tự đại diện, audit và dữ liệu lộ ra."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.core.schemas import Identity
from opsagent.policy import audit
from opsagent.search import fold
from opsagent.stock_transfers import StockTransfers
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[1]
SKU = "milk_dongxanh_1l"


def test_fold_removes_vietnamese_marks():
    assert fold("  Nhân VẬT   Phúc Đạt ") == "nhan vat phuc dat"


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit"))
    db = tmp_path / "db"
    seed(output=db)
    with closing(sqlite3.connect(db / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=200 WHERE sku=? AND branch='kho_go_vap'", (SKU,))
        conn.commit()
    app = create_app(tmp_path / "uc03", ROOT / "data/hr", trace_dir=tmp_path / "tr", db_dir=db)
    with TestClient(app, base_url="http://localhost"):

        def login(code):
            c = TestClient(app, base_url="http://localhost")
            r = c.post("/api/login", json={"code": code})
            assert r.status_code == 200, code
            c.headers["x-csrf-token"] = r.json()["csrf_token"]
            return c

        yield login, db, tmp_path / "audit" / "audit.jsonl"


def keys(client, q):
    r = client.get("/api/search", params={"q": q})
    assert r.status_code == 200, r.text
    return {g["key"]: g for g in r.json()["groups"]}


def test_search_needs_login_and_two_chars(web):
    login, _db, _a = web
    assert (
        TestClient(login.__closure__[0].cell_contents, base_url="http://localhost").get("/api/search?q=ab").status_code
        == 401
    )
    c = login("giamdoc")
    assert c.get("/api/search?q=a").status_code == 422
    assert c.get("/api/search?q=%20a%20").status_code == 422


def test_groups_follow_permissions_and_hidden_groups_are_absent(web):
    login, _db, _a = web
    director = keys(login("giamdoc"), "mộc")
    assert "employees" in director  # giám đốc xem được danh bạ
    shop = keys(login("quanly-q1"), "sữa")
    assert set(shop) <= {"items", "requests"} and "items" in shop
    assert "employees" not in keys(login("quanly-q1"), "mộc")
    # khách hàng chỉ hiện cho vai trò có quyền sales.crm (giám đốc), không hiện cho quản lý quán
    with closing(sqlite3.connect(_db / "crm.db")) as conn:
        name = conn.execute("SELECT name FROM customers ORDER BY customer_id LIMIT 1").fetchone()[0]
    assert "customers" in keys(login("giamdoc"), name)
    assert "customers" not in keys(login("quanly-q1"), name)
    # tài xế không có nhóm nào dù gõ đúng tên mặt hàng
    assert keys(login("taixe"), "sữa") == {}


def test_accent_insensitive_and_wildcards_are_literal(web):
    login, _db, _a = web
    c = login("giamdoc")
    with_marks = keys(c, "Phúc")
    without = keys(c, "phuc")
    assert with_marks and {k: [i["title"] for i in g["items"]] for k, g in with_marks.items()} == {
        k: [i["title"] for i in g["items"]] for k, g in without.items()
    }
    assert keys(c, "%%") == {} and keys(c, "__") == {} and keys(c, "a%") == {}
    assert all(len(g["items"]) <= 5 for g in keys(c, "mo").values())


def test_search_does_not_write_audit(web):
    login, _db, audit_file = web
    c = login("giamdoc")
    before = audit_file.read_text(encoding="utf-8") if audit_file.exists() else ""
    for q in ("mo", "moc", "sua", "phuc"):
        c.get("/api/search", params={"q": q})
    after = audit_file.read_text(encoding="utf-8") if audit_file.exists() else ""
    assert after == before


def ident(uid, role, branch, department="ops"):
    return Identity(user_id=uid, role=role, branch=branch, department=department, channel="web", channel_user_id=uid)


def test_history_of_transfer_has_only_safe_fields_and_respects_visibility(web):
    login, db, audit_file = web
    manager, approver, warehouse = login("quanly-q1"), login("quanly-kho"), login("nhanvien-kho")
    with audit.via_context("assistant"):  # phiếu do trợ lý soạn, người dùng xác nhận
        row = StockTransfers(db).create(ident("emp_011", "manager", "q1"), "r1", SKU, "q1", 5)
    aid = row["approval_id"]
    assert approver.post(f"/api/assistant/approvals/{aid}/decision", json={"decision": "approved"}).status_code == 200
    step = warehouse.post(
        f"/api/transfers/{row['request_id']}/step", json={"action": "handover", "driver_user_id": "emp_driver_001"}
    )
    assert step.status_code == 200

    events = manager.get(f"/api/history/{aid}").json()["events"]
    assert [e["action"] for e in events] == ["Gửi yêu cầu chuyển hàng", "Duyệt phiếu", "Kho giao cho tài xế"]
    assert all(set(e) == {"actor", "action", "at", "source"} for e in events)
    assert events[0]["source"] == "Qua trợ lý"
    assert events[1]["source"] == "Người bấm trực tiếp" and events[2]["source"] == "Người bấm trực tiếp"
    for e in events:
        for value in e.values():
            assert "{" not in value and "stk_" not in value and "apr_" not in value
    assert approver.get(f"/api/history/{aid}").status_code == 200  # người duyệt xem được phiếu thì xem được lịch sử
    # người ngoài không xem được và không biết phiếu có tồn tại hay không
    assert warehouse.get(f"/api/history/{aid}").status_code == 404
    assert warehouse.get("/api/history/apr_khong_co").status_code == 404
    assert audit_file.exists()


def test_history_of_real_leave_request_and_assistant_source(web):
    login, _db, _a = web
    staff, approver, other = login("nhanvien-012"), login("quanly-q1"), login("nhanvien-014")
    r = staff.post(
        "/api/leave",
        json={
            "message": "Xin nghỉ phép năm ngày 2/11/2026",
            "request_approval": True,
            "submitted_at": "2026-10-31T09:00:00+07:00",
        },
    )
    assert r.status_code == 200
    [req] = staff.get("/api/requests").json()["items"]
    approver.post(f"/api/assistant/approvals/{req['id']}/decision", json={"decision": "rejected", "note": "Hết phép"})
    events = staff.get(f"/api/history/{req['id']}").json()["events"]
    assert [e["action"] for e in events] == ["Gửi yêu cầu", "Từ chối phiếu"]
    assert [e["source"] for e in events] == ["Người bấm trực tiếp"] * 2
    # nhật ký chung không có phiếu này (đổi thư mục audit) thì đọc nhật ký của phần nhân sự
    _a.rename(_a.with_name("cu.jsonl"))
    again = staff.get(f"/api/history/{req['id']}").json()["events"]
    assert [e["source"] for e in again] == ["Người bấm trực tiếp"] * 2
    assert events[0]["actor"] == "Nhân vật Quỳnh Mộc" and events[1]["actor"] == "Nhân vật Phúc Mộc"
    assert all("Hết phép" not in json.dumps(e, ensure_ascii=False) for e in events)  # không lộ ghi chú
    assert other.get(f"/api/history/{req['id']}").status_code == 404


def test_search_requests_group_finds_own_request_only(web):
    login, db, _a = web
    StockTransfers(db).create(ident("emp_011", "manager", "q1"), "r1", SKU, "q1", 5)
    assert "requests" in keys(login("quanly-q1"), "chuyen hang")
    assert "requests" not in keys(login("nhanvien-014"), "chuyen hang")


def test_history_source_is_manual_when_created_through_the_action_api(web):
    """Tool kho chạy ở luồng phụ: `via` phải đi theo, nếu không lịch sử hiện "Không rõ"."""
    login, _db, _audit = web
    manager = login("quanly-q1")
    res = manager.post("/api/actions/ops.create_stock_request", json={"inputs": {"sku": SKU, "qty": 5}})
    assert res.status_code == 200 and res.json()["approval_id"], res.text
    events = manager.get(f"/api/history/{res.json()['approval_id']}").json()["events"]
    assert [e["source"] for e in events] == ["Người bấm trực tiếp"]
