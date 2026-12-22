"""Tái hiện #197 bằng app HTTP thật: tài xế được chọn thấy chuyến, tài xế khác thì không.

Luồng phía server đúng; phần thiếu là báo cho tài xế, nên các test dưới cũng khoá phần giao diện
(thẻ chuyến ở /home, tự tải lại ở /transfers, nhãn menu điện thoại).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.approvals import ApprovalService
from opsagent.core.schemas import Identity
from opsagent.stock_transfers import StockTransfers
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[2]
SKU = "milk_dongxanh_1l"


class _FakeWorkflow:
    def __init__(self, *_a, **_kw) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeSchedule:
    def list_jobs(self, _ident):
        return []


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "db"
    seed(output=db)
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
        db_dir=db,
    )
    with TestClient(app, base_url="http://localhost") as anon:
        yield app, anon, db


def login(app, code):
    client = TestClient(app, base_url="http://localhost")
    resp = client.post("/api/login", json={"code": code})
    assert resp.status_code == 200, (code, resp.text)
    client.headers["x-csrf-token"] = resp.json()["csrf_token"]
    return client, Identity(**resp.json()["identity"])


def test_driver_account_is_offered_and_matches_selectable_driver(env):
    app, anon, db = env
    accounts = {a["employee_id"]: a["code"] for a in anon.get("/api/login/accounts").json()}
    assert accounts.get("emp_driver_001") == "taixe"
    warehouse, _ = login(app, "nhanvien-kho")
    selectable = {d["employee_id"] for d in warehouse.get("/api/transfers/drivers").json()["items"]}
    assert "emp_driver_001" in selectable
    # Mọi tài xế chọn được đều đăng nhập được (cùng thư mục DB cho web và trợ lý).
    assert selectable <= set(accounts)


def test_selected_driver_sees_trip_other_driver_does_not(env):
    app, _anon, db = env
    manager, manager_id = login(app, "quanly-q1")
    warehouse, _ = login(app, "nhanvien-kho")
    driver, driver_id = login(app, "taixe")
    assert driver.get("/api/transfers").json() == {"items": []}

    row = StockTransfers(db).create(manager_id, "run1", SKU, "q1", 5)
    ApprovalService(approvals_db=db / "approvals.db").decide(
        Identity(
            user_id="emp_009", department="ops", role="manager", branch="kho_go_vap", channel="web", channel_user_id="x"
        ),
        row["approval_id"],
        "approved",
    )
    # Chưa giao: tài xế chưa thấy gì (đây là bước "chờ nhân viên kho bấm Giao cho tài xế").
    assert driver.get("/api/transfers").json()["items"] == []

    step = warehouse.post(
        f"/api/transfers/{row['request_id']}/step", json={"action": "handover", "driver_user_id": "emp_driver_001"}
    )
    assert step.status_code == 200, step.text
    trips = driver.get("/api/transfers").json()["items"]
    assert [(t["request_id"], t["status"]) for t in trips] == [(row["request_id"], "handed_over")]

    # Tài xế khác (cùng vai trò, không được chọn) không thấy và không bấm nhận được.
    other = Identity(
        user_id="emp_driver_002",
        department="ops",
        role="driver",
        branch="kho_go_vap",
        channel="web",
        channel_user_id="y",
    )
    assert StockTransfers(db).list(other) == []

    picked = driver.post(
        f"/api/transfers/{row['request_id']}/step",
        json={"action": "pickup", "assignment_id": trips[0]["assignment_id"]},
    )
    assert picked.status_code == 200 and picked.json()["status"] == "in_transit"


def test_home_tells_driver_about_waiting_trips(env):
    _app, anon, _db = env
    html = anon.get("/home").text
    assert "innerHTML" not in html
    assert 'id.role === "driver"' in html
    assert '"/api/transfers"' in html and 'href: "/transfers"' in html
    assert 'status === "handed_over"' in html


def test_transfers_page_refreshes_safely(env):
    _app, anon, _db = env
    html = anon.get("/transfers").text
    assert "innerHTML" not in html
    assert "setInterval" in html and "30000" in html
    assert 'document.visibilityState === "visible"' in html
    # Không tải lại khi đang nhập (focus, chữ đã gõ, hộp thoại) hoặc khi có request đang chạy.
    assert "document.activeElement" in html and "textarea, input, select" in html
    assert "dialog[open]" in html
    assert "if (auto && (busy || userIsEditing())) return;" in html
    # Nút "Làm mới" không được truyền sự kiện vào tham số auto.
    assert "onclick:reload" in html


def test_mobile_tab_labels_have_diacritics(env):
    _app, anon, _db = env
    js = anon.get("/web/app.js").text
    assert "Ph? duy?t" not in js and "Duy?t" not in js
    assert 'tab("/approvals", "Duyệt"' in js and 'tab("/requests", "Yêu cầu"' in js


def test_pages_outside_the_role_are_refused_and_never_linked(env):
    """Gõ thẳng đường dẫn cũng bị chặn; tìm kiếm không trả link tới trang ngoài quyền."""
    from opsagent.policy.engine import get_engine

    app, anon, _db = env
    staff, _identity = login(app, "nhanvien-012")
    pages = set(staff.get("/api/actions").json()["pages"])
    assert "/inventory" in pages and "/approvals" not in pages and "/transfers" not in pages
    for path in get_engine().pages:
        for url in (path, path + "?x=1"):
            assert staff.get(url).status_code == (200 if path in pages else 403), url
    denied = staff.get("/transfers").text
    assert "không được mở trang này" in denied and "Soạn hàng" not in denied
    assert staff.get("/approvals-inbox").status_code == 403
    # Nhân viên xem được tồn kho quán mình nhưng không tạo được phiếu, kể cả gọi thẳng API
    seen = staff.post("/api/actions/ops.list_stock", json={"inputs": {}}).json()
    assert seen["status"] == "done" and seen["output"]["items"]
    assert {i["branch"] for i in seen["output"]["items"]} == {"q1"}
    order = {"inputs": {"sku": SKU, "qty": 5, "branch": "q1"}}
    made = staff.post("/api/actions/ops.create_stock_request", json=order).json()
    assert made["status"] == "failed" and made["error"]["code"] == "policy_denied"
    accountant, _ = login(app, "ketoan")
    assert accountant.get("/inventory").status_code == 403
    query = {"q": "sữa"}
    assert "items" in {g["key"] for g in staff.get("/api/search", params=query).json()["groups"]}
    assert "items" not in {g["key"] for g in accountant.get("/api/search", params=query).json()["groups"]}
    assert anon.get("/inventory").status_code == 200  # chưa đăng nhập: khung trống, tự chuyển tới /login
