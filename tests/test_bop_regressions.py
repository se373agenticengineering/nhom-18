"""Hồi quy cho các lỗi nghiệp vụ phát hiện khi chạy thử toàn app (tháng 12/2026).

Mỗi nhóm test tái hiện một lỗi thật trên giao diện; chạy trên dữ liệu seed trong thư mục tạm, không gọi mạng.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from opsagent.api.demo_agent import _confirm_writes, _default_finance_handler, _default_sales_handler
from opsagent.assistant.departments.ops import OpsHandler
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, Subtask
from opsagent.finance.workflow import FinanceWorkflow
from opsagent.hr.workflow import HRWorkflow
from opsagent.marketing.evaluator import generate_reviewed_content_plan
from opsagent.marketing.schemas import ContentPlanRequest
from opsagent.mcp.inventory_mcp import InventoryTools
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[1]
INVOICES = ROOT / "data" / "invoices"
SUBMITTED = "2026-10-31T09:00:00+07:00"


def who(user_id, department, role, branch="hq"):
    return Identity(
        user_id=user_id, department=department, role=role, branch=branch, channel="web", channel_user_id=user_id
    )


DIRECTOR = who("emp_001", "ops", "director")
ACCOUNTANT = who("emp_005", "finance", "staff")
SALES = who("emp_018", "sales", "staff", "q3")
MARKETER = who("emp_007", "marketing", "manager")
STAFF = who("emp_012", "ops", "staff", "q1").model_dump()
STORE_MANAGER = who("emp_011", "ops", "manager", "q1").model_dump()


@pytest.fixture
def db(tmp_path):
    seed(output=tmp_path / "var")
    return tmp_path / "var"


# --- 1. Đơn nghỉ phép trùng ngày bị trừ phép hai lần -------------------------------------------------------------


@pytest.fixture
def hr(tmp_path):
    flow = HRWorkflow(tmp_path / "hr", ROOT / "data/hr")
    yield flow
    flow.close()


def leave(flow, text, user=STAFF):
    return flow.review(user, text, SUBMITTED, request_approval=True)


def remaining(flow, user_id="emp_012"):
    return flow.repository.balances(user_id, 2026)["annual_days"]


@pytest.mark.parametrize("approve_first", [True, False])
@pytest.mark.parametrize(
    "second",
    [
        "Cho em nghỉ phép năm ngày 02/11/2026.",
        "Cho em nghỉ phép năm từ ngày 02/11/2026 đến 03/11/2026.",
        "Cho em nghỉ phép năm nửa ngày buổi sáng 02/11/2026.",
    ],
)
def test_overlapping_leave_is_not_submitted_again(hr, approve_first, second):
    first = leave(hr, "Cho em nghỉ phép năm ngày 02/11/2026.")
    if approve_first:
        assert hr.resume(STORE_MANAGER, first["approval_id"], "approved")["error"] is None
    again = leave(hr, second)
    assert not again.get("approval_id")
    assert "02/11/2026" in " ".join(again["output"]["reasons"])
    assert remaining(hr) == ("4" if approve_first else "5")


def test_morning_then_afternoon_of_the_same_day_is_allowed(hr):
    for session in ("sáng", "chiều"):
        sent = leave(hr, f"Cho em nghỉ phép năm nửa ngày buổi {session} 02/11/2026.")
        assert hr.resume(STORE_MANAGER, sent["approval_id"], "approved")["error"] is None
    assert remaining(hr) in ("4", "4.0")


def test_rejected_leave_can_be_submitted_again(hr):
    first = leave(hr, "Cho em nghỉ phép năm ngày 02/11/2026.")
    hr.resume(STORE_MANAGER, first["approval_id"], "rejected", "Đổi ngày")
    assert leave(hr, "Cho em nghỉ phép năm ngày 02/11/2026.")["approval_id"]


def test_two_old_duplicate_requests_approved_together_deduct_once(hr):
    """Hai phiếu trùng đã nằm sẵn trong hàng đợi từ bản cũ: duyệt cùng lúc cũng chỉ trừ một lần."""
    first = leave(hr, "Cho em nghỉ phép năm ngày 02/11/2026.")
    with hr.repository.connect() as conn:
        row = dict(conn.execute("SELECT * FROM approvals WHERE approval_id=?", (first["approval_id"],)).fetchone()) | {
            "approval_id": "apr_old_copy",
            "run_id": "run_old_copy",
        }
        conn.execute(
            f"INSERT INTO approvals ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
            tuple(row.values()),
        )

    def approve(approval_id):
        try:
            hr.repository.decide_approval(approval_id, STORE_MANAGER, "approved")
            hr.repository.apply_leave(approval_id, STORE_MANAGER)
            return True
        except Exception:  # noqa: BLE001 - phiếu thứ hai phải bị từ chối
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(approve, [first["approval_id"], "apr_old_copy"]))
    assert sorted(outcomes) == [False, True]
    assert remaining(hr) == "4"


# --- 2. Nhân viên văn phòng không có ca nên không gửi được đơn -----------------------------------------------------


def test_every_office_employee_can_submit_leave(db):
    flow = HRWorkflow(db / "uc03", ROOT / "data/hr", company_db=db / "hr.db")
    try:
        with closing(sqlite3.connect(db / "hr.db")) as conn:
            rows = conn.execute(
                "SELECT employee_id, department, role, branch FROM employees "
                "WHERE branch='hq' AND status='active' AND manager_id IS NOT NULL ORDER BY employee_id"
            ).fetchall()
        assert len(rows) >= 5
        blocked = {}
        for user_id, department, role, branch in rows:
            res = leave(
                flow, "Cho em nghỉ phép năm ngày 09/11/2026.", who(user_id, department, role, branch).model_dump()
            )
            if not res.get("approval_id"):
                blocked[user_id] = res.get("error") or res["output"]["reasons"]
            else:
                assert res["output"]["requested_days"] == "1"
        assert blocked == {}
    finally:
        flow.close()


def test_office_weekend_is_not_a_working_day(db):
    flow = HRWorkflow(db / "uc03", ROOT / "data/hr", company_db=db / "hr.db")
    try:
        # 06/11/2026 là thứ Sáu, 09/11/2026 là thứ Hai: nghỉ xuyên cuối tuần chỉ tính 2 ngày công.
        res = leave(flow, "Cho em nghỉ phép năm từ ngày 06/11/2026 đến 09/11/2026.", ACCOUNTANT.model_dump())
        assert res["output"]["requested_days"] == "2"
    finally:
        flow.close()


# --- 3. Hoá đơn trùng lọt qua khi phiếu chi đầu tiên chưa vào sổ ---------------------------------------------------


@pytest.fixture
def finance(db, tmp_path):
    from evals.scorers.uc_04 import MOCK_SUPPLIER_BANKS

    with closing(sqlite3.connect(db / "ledger.db")) as conn:
        for tax_code, account in MOCK_SUPPLIER_BANKS.items():
            conn.execute("UPDATE suppliers SET bank_account=? WHERE tax_code=?", (account, tax_code))
        conn.commit()
    flow = FinanceWorkflow(
        tmp_path / "uc04",
        ledger_db=db / "ledger.db",
        approvals_db=db / "approvals.db",
        audit_path=tmp_path / "audit.jsonl",
    )
    flow.repository.sync_procurement_yaml(ROOT / "data/company/procurement.yaml")
    yield flow
    flow.close()


def invoice(number):
    return next(INVOICES.glob(f"inv_{number}*"))


def pending(db, kind):
    with closing(sqlite3.connect(db / "approvals.db")) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM approvals WHERE kind=? AND status='pending_approval'", (kind,)
        ).fetchone()[0]


def test_same_invoice_is_a_duplicate_while_first_payment_waits(db, finance):
    before = pending(db, "payment_request")
    first = finance.run(ACCOUNTANT, invoice("001"))
    assert first["reconciliation"]["status"] == "matched"
    second = finance.run(ACCOUNTANT, invoice("010"))
    assert second["reconciliation"]["status"] == "duplicate"
    assert first["approval_id"] in second["reconciliation"]["notes"]
    assert not second.get("approval_id")
    assert pending(db, "payment_request") == before + 1


def test_invoice_can_be_sent_again_after_rejection(db, finance):
    first = finance.run(ACCOUNTANT, invoice("001"))
    with closing(sqlite3.connect(db / "approvals.db")) as conn:
        conn.execute("UPDATE approvals SET status='rejected' WHERE approval_id=?", (first["approval_id"],))
        conn.commit()
    second = finance.run(ACCOUNTANT, invoice("010"))
    assert second["reconciliation"]["status"] == "matched"
    assert second["approval_id"] and second["approval_id"] != first["approval_id"]


def test_rescanning_a_bank_change_invoice_keeps_one_alert(db, finance):
    before = pending(db, "supplier_bank_change")
    ids = {finance.run(ACCOUNTANT, invoice("015"))["approval_id"] for _ in range(3)}
    assert len(ids) == 1
    assert pending(db, "supplier_bank_change") == before + 1


def test_duplicate_invoice_answer_is_readable(db, finance, tmp_path):
    finance.run(ACCOUNTANT, invoice("001"))
    handler = _default_finance_handler(db, audit_path=tmp_path / "audit.jsonl")
    res = handler(
        Subtask(id="t1", department="finance", action="reconcile_invoice", inputs={"file": invoice("010").name}),
        ACCOUNTANT,
    )
    assert "trùng" in res.summary and "duplicate" not in res.summary


# --- 4. Báo giá qua trợ lý phải nhận tên khách và tên sản phẩm -----------------------------------------------------


def add_customer(db, customer_id, name, tier="standard"):
    with closing(sqlite3.connect(db / "crm.db")) as conn:
        conn.execute(
            "INSERT INTO customers (customer_id,name,phone,email,tier,created_at) VALUES (?,?,?,?,?,?)",
            (customer_id, name, "09" + customer_id[-2:] * 4, "khach@example.test", tier, "2026-10-01T00:00:00+07:00"),
        )
        conn.commit()


def quote(db, tmp_path, **inputs):
    handler = _default_sales_handler(db, tmp_path / "audit.jsonl", tmp_path / "traces")
    return handler(Subtask(id="t1", department="sales", action="preview_quote", inputs=inputs), SALES)


def test_quote_accepts_customer_and_product_names(db, tmp_path):
    add_customer(db, "cust_may_71", "Quán Mây Chiều (chị Hạnh)", "silver")
    res = quote(
        db,
        tmp_path,
        customer_id="chị Hạnh quán Mây Chiều",
        items=[{"sku": "cà phê rang đậm", "quantity": 20, "unit": "kg"}],
    )
    assert res.status == "done", res.summary
    assert res.output["customer_id"] == "cust_may_71"
    assert res.output["lines"][0]["sku"] == "CF-02"
    assert res.output["total"] == 280_000 * 20 * 95 // 100


def test_quote_converts_weight_to_packs(db, tmp_path):
    add_customer(db, "cust_may_71", "Quán Mây Chiều")
    res = quote(db, tmp_path, customer_id="Mây Chiều", items=[{"sku": "trà lài", "quantity": 5, "unit": "kg"}])
    assert res.output["lines"][0]["quantity"] == 10
    assert res.output["total"] == 1_600_000


def test_quote_asks_when_product_or_customer_is_ambiguous(db, tmp_path):
    add_customer(db, "cust_may_71", "Quán Mây Chiều")
    add_customer(db, "cust_may_72", "Quán Mây Sớm")
    product = quote(db, tmp_path, customer_id="Mây Chiều", items=[{"sku": "cà phê", "quantity": 2}])
    assert product.output["status"] == "needs_info" and "total" not in product.output
    assert {o["sku"] for o in product.output["product_options"][0]["options"]} >= {"CF-01", "CF-02"}
    buyer = quote(db, tmp_path, customer_id="quán Mây", items=[{"sku": "CF-01", "quantity": 2}])
    assert {c["customer_id"] for c in buyer.output["customer_options"]} == {"cust_may_71", "cust_may_72"}
    missing = quote(db, tmp_path, customer_id="quán Không Có Thật", items=[{"sku": "CF-01", "quantity": 2}])
    assert missing.output["status"] == "needs_info" and "Không tìm thấy khách" in missing.summary


# --- 5. Bản nháp chuyển hàng với tên hàng chưa xác định được --------------------------------------------------------


def stock_draft(db, sku):
    agents = _confirm_writes({"ops": OpsHandler(db).handle}, db)
    task = Subtask(
        id="t1", department="ops", action="create_stock_request", inputs={"sku": sku, "qty": 5, "branch": "q1"}
    )
    return agents["ops"](task, STORE_ID).output["draft"]


STORE_ID = who("emp_011", "ops", "manager", "q1")


def test_draft_never_keeps_an_unknown_item(db):
    with closing(sqlite3.connect(db / "inventory.db")) as conn:
        names = dict(conn.execute("SELECT sku, name FROM items"))
    for raw in [*names, *names.values(), "sữa", "sữa tươi", "cà phê", "hàng không tồn tại"]:
        draft = stock_draft(db, raw)
        if draft["inputs"]["sku"]:
            assert draft["inputs"]["sku"] in names
        else:
            assert "sku" in draft["missing"]
            assert all(option["value"] in names for option in draft["options"]["sku"])
    milk = stock_draft(db, "sữa tươi")
    chosen = {milk["inputs"]["sku"]} if milk["inputs"]["sku"] else {o["value"] for o in milk["options"]["sku"]}
    assert any("sữa" in names[sku].lower() for sku in chosen)


# --- 6. Giám đốc hỏi tồn kho chỉ thấy trụ sở ------------------------------------------------------------------------


@pytest.mark.parametrize("branch", [None, "hq"])
def test_director_sees_low_stock_of_the_whole_chain(db, branch):
    tools = InventoryTools(db)
    expected = [r for r in tools.call("list_stock", DIRECTOR)["items"] if r["quantity"] <= r["min_stock_level"]]
    assert expected
    inputs = {"branch": branch} if branch else {}
    task = Subtask(id="t1", department="ops", action="list_below_min", inputs=inputs)
    res = OpsHandler(db).handle(task, DIRECTOR)
    assert res.output["count"] == len(expected)
    assert "hq" not in res.summary and "Toàn chuỗi" in res.summary
    full = OpsHandler(db).handle(Subtask(id="t2", department="ops", action="list_stock", inputs=inputs), DIRECTOR)
    assert full.output["count"] == tools.call("list_stock", DIRECTOR)["count"]


# --- 7. Lịch Marketing bỏ sót ý trong yêu cầu -----------------------------------------------------------------------


def post(day, product="drink_milk"):
    return {
        "publish_date": f"2026-12-{day:02d}",
        "publish_time": "08:30",
        "channel": "facebook",
        "topic": "Giới thiệu menu",
        "product_ids": [product],
        "key_message": "Cà phê sữa Gỗ Mộc",
        "cta": "Ghé Gỗ Mộc hôm nay",
        "draft": "Cà phê sữa giá 35.000 đồng mỗi ly. Ghé Gỗ Mộc hôm nay nhé.",
        "promotion_claims": [],
    }


JUDGE = json.dumps(
    {"voice": True, "clarity": True, "cta": True, "feedback": "Đạt.", "product_mentions": [], "offer_statements": []}
)


def test_marketing_plan_reports_brief_items_without_data(monkeypatch):
    """Không có mô hình embedding vẫn soạn được lịch; mỗi ý trong yêu cầu có bài hoặc có thông báo thiếu dữ liệu."""

    def no_model():
        raise ImportError("sentence_transformers")

    monkeypatch.setattr("opsagent.marketing.workflow.default_retriever", no_model)
    coverage = [
        {"item": "Cà phê sữa", "post_numbers": [1, 2]},
        {"item": "Trà sen vàng", "post_numbers": [], "missing_reason": "Chưa có trong danh mục"},
    ]
    short = json.dumps({"month": "2026-12", "posts": [post(5)], "brief_coverage": coverage[1:]}, ensure_ascii=False)
    full = json.dumps(
        {"month": "2026-12", "posts": [post(d) for d in (2, 5, 9, 12, 16, 19, 23, 28)], "brief_coverage": coverage},
        ensure_ascii=False,
    )
    writer = FakeLLMClient([short, full])
    request = ContentPlanRequest(month="2026-12", channels=["facebook"], brief="Nhấn Cà phê sữa và Trà sen vàng")
    result = generate_reviewed_content_plan(MARKETER, request, writer, judge_llm=FakeLLMClient([JUDGE] * 8))
    assert result.error is None and len(result.draft.posts) == 8
    assert any("Trà sen vàng" in notice for notice in result.notices)
    assert not any("Cà phê sữa" in notice for notice in result.notices)
