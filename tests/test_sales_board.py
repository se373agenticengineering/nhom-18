"""Trang CRM: danh sách, hồ sơ, bảng deal và báo giá khớp số liệu và đúng phạm vi người xem."""

import re
from datetime import date
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from scripts.demo_data import CUSTOMERS, DEALS
from scripts.seed import seed

API = "/api/sales/uc05"


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    root = tmp_path_factory.mktemp("board")
    patch = pytest.MonkeyPatch()
    patch.setenv("OPSAGENT_LIVE_LLM", "0")
    patch.setenv("OPSAGENT_TODAY", "2026-12-22")
    patch.setenv("OPSAGENT_AUDIT_DIR", str(root / "audit"))
    db = root / "db"
    seed(output=db, demo=True, today=date(2026, 12, 22))
    app = create_app(
        data_dir=root / "hr", db_dir=db, schedule_dir=db, trace_dir=root / "traces", enable_scheduler=False
    )

    def login(code):
        client = TestClient(app)
        client.headers["X-CSRF-Token"] = client.post("/api/login", json={"code": code}).json()["csrf_token"]
        return client

    yield login, db
    patch.undo()


def test_customer_list_filters_and_pages(web):
    client = web[0]("banhang")
    first = client.get(API + "/board/customers").json()
    assert (first["total"], first["pages"], len(first["customers"])) == (len(CUSTOMERS), 3, 10)
    ids = {
        c["customer_id"] for p in (1, 2, 3) for c in client.get(f"{API}/board/customers?page={p}").json()["customers"]
    }
    assert len(ids) == len(CUSTOMERS)
    hanh = client.get(API + "/board/customers", params={"query": "may chieu"}).json()
    assert [c["customer_id"] for c in hanh["customers"]] == ["cust_004"]
    gold = client.get(API + "/board/customers", params={"tier": "gold", "stage": "won"}).json()["customers"]
    assert gold and all((c["tier"], c["stage"]) == ("gold", "won") for c in gold)
    assert client.get(API + "/board/customers", params={"tier": "vip"}).status_code == 422


def test_deal_board_totals_and_move(web):
    client = web[0]("banhang")
    board = client.get(API + "/board/deals").json()["columns"]
    assert [c["stage"] for c in board] == ["lead", "qualified", "proposal", "won", "lost"]
    assert sum(c["total"] for c in board) == sum(d[2] for d in DEALS)
    assert all(c["total"] == sum(d["value"] for d in c["deals"]) and c["count"] == len(c["deals"]) for c in board)
    body = {"customer_id": "cust_010", "stage": "qualified", "note": "Đã thử mẫu, hẹn báo giá."}
    assert client.post(API + "/deal", json=body).status_code == 200
    moved = client.get(API + "/board/customers/cust_010").json()["deal"]
    assert (moved["stage"], moved["value"], moved["owner"]) == (
        "qualified",
        3_000_000,
        client.get("/api/me").json()["identity"]["user_id"],
    )


def test_quote_total_matches_screen_file_and_recount(web):
    login, db = web
    client = login("banhang")
    body = {"customer_id": "cust_004", "items": [{"sku": "CF-03", "quantity": 20}, {"sku": "TEA-02", "quantity": 3}]}
    prices = {i["sku"]: i["unit_price"] for i in client.get(API + "/catalog").json()["items"]}
    subtotal = sum(prices[i["sku"]] * i["quantity"] for i in body["items"])
    expected = subtotal - round(subtotal * 5 / 100)
    saved = client.post(API + "/quotes", json=body).json()
    assert saved["status"] == "saved"
    shown = next(q for q in client.get(API + "/board/quotes").json()["quotes"] if q["quote_id"] == saved["quote_id"])
    with ZipFile(db / "quotes" / saved["filename"]) as archive:
        text = archive.read("word/document.xml").decode()
    in_file = int(re.search(r"Tổng thanh toán: ([\d,]+)", text)[1].replace(",", ""))
    assert saved["total"] == shown["total"] == in_file == expected
    assert shown["can_download"] and shown["has_draft"]
    assert [q["quote_id"] for q in client.get(API + "/board/customers/cust_004").json()["quotes"]] == [
        saved["quote_id"]
    ]


def test_quote_visibility_and_big_discount(web):
    login, _ = web
    staff, manager, director = login("banhang"), login("truongbanhang"), login("giamdoc")
    body = {"customer_id": "cust_008", "items": [{"sku": "CF-01", "quantity": 5}], "discount": 15}
    pending = staff.post(API + "/quotes", json=body).json()
    assert pending["status"] == "waiting_approval"

    def find(client):
        return [q for q in client.get(API + "/board/quotes").json()["quotes"] if q["quote_id"] == pending["quote_id"]]

    assert find(staff)[0]["status"] == "waiting_approval"
    assert find(manager) and find(director) and not find(manager)[0]["can_download"]
    own = manager.post(API + "/quotes", json={**body, "discount": 10}).json()
    assert own["status"] == "saved"
    assert own["quote_id"] not in {q["quote_id"] for q in staff.get(API + "/board/quotes").json()["quotes"]}
    assert staff.get(f"{API}/quotes/{own['quote_id']}").status_code == 404


@pytest.mark.parametrize(
    "code", ["nhanvien-012", "quanly-q1", "nhansu", "ketoan", "marketing", "cskh", "quantri", "taixe"]
)
def test_other_departments_cannot_open_crm(web, code):
    client = web[0](code)
    for path in ("/board/customers", "/board/customers/cust_001", "/board/deals", "/board/quotes", "/catalog"):
        assert client.get(API + path).status_code == 403, path


def test_support_mail_only_for_people_who_may_read_the_inbox(web):
    login, _ = web
    assert login("banhang").get(API + "/board/customers/cust_001").json()["emails"] is None
    assert login("giamdoc").get(API + "/board/customers/cust_001").json()["emails"]
    assert login("banhang").get(API + "/board/customers/khong-co").status_code == 404


def test_home_brief_shows_only_what_the_viewer_may_see(web):
    login, _ = web
    director = login("giamdoc").get("/api/home/brief").json()
    assert director["payables"]["count"] == 4 and director["payables"]["total"] == 17_430_000
    assert director["transfers"] == {"open": 2, "explain": 0, "short": 1}
    assert login("nhanvien-012").get("/api/home/brief").json() == {"payables": None, "transfers": None}
    store = login("quanly-q1").get("/api/home/brief").json()
    assert store["payables"] is None and store["transfers"]["open"] == 1
