"""Ca biên UC-05 trên SQLite và transport MCP thật."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from pydantic import ValidationError

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.core.schemas import Identity
from opsagent.mcp.client import MCPClient
from opsagent.sales import quote as quote_module
from opsagent.sales.crm import SalesError
from opsagent.sales.quote import QuoteForm, catalog, quote_amounts
from opsagent.sales.service import SalesService, sales_run_id
from scripts.seed import seed

CALLER = Identity(
    user_id="emp_018", department="sales", role="staff", branch="q3", channel="web", channel_user_id="sales"
)
MANAGER = CALLER.model_copy(update={"user_id": "emp_006", "role": "manager", "branch": "hq"})
CUSTOMER = {"name": "Đại lý Hoa Gỗ", "phone": "0900000588", "email": "hoa@example.test", "confirm": True}
LINE = {"sku": "CF-01", "quantity": 2}
RAW = {"customer_id": "cust_001", "items": [LINE], "discount": 15}


@pytest.fixture
def workspace(tmp_path):
    db = tmp_path / "db"
    seed(output=db)
    audit = tmp_path / "audit.jsonl"
    return (
        db,
        SalesService(db, tmp_path / "traces", audit_path=audit),
        ApprovalService(approvals_db=db / "approvals.db", audit_path=audit),
    )


def issue(service, raw=RAW):
    return service.issue(CALLER, sales_run_id(), QuoteForm.model_validate(raw))


def write_customer(service, form=CUSTOMER):
    return service.call("crm_mcp", "create_customer", CALLER, sales_run_id(), form=form)


def test_parallel_customer_creates_only_one_record(workspace):
    db, service, _ = workspace
    barrier = Barrier(2)

    def create(phone):
        barrier.wait(timeout=10)
        return write_customer(service, CUSTOMER | {"phone": phone})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ["0900000588", "+84 900 000 588"]))
    assert sorted(res["status"] for res in results) == ["created", "needs_confirmation"]
    with closing(sqlite3.connect(db / "crm.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM customers WHERE phone=?", ("0900000588",)).fetchone() == (1,)
    created = next(res for res in results if res["status"] == "created")
    duplicate = next(res for res in results if res["status"] == "needs_confirmation")
    assert duplicate["customers"][0]["customer_id"] == created["customer_id"]


def test_timeout_after_crm_commit_reports_uncertainty_and_does_not_replay(workspace, monkeypatch):
    db, service, _ = workspace
    original = MCPClient._once
    attempts = []

    def lose_first_reply(client, tool, arguments):
        result = original(client, tool, arguments)
        if tool == "create_customer":
            attempts.append(result["status"])
            if len(attempts) == 1:
                assert result["status"] == "created"
                return {"error": {"code": "tool_timeout", "message": "Response lost", "retryable": True}}
        return result

    monkeypatch.setattr(MCPClient, "_once", lose_first_reply)
    first = write_customer(service)
    assert first["error"]["code"] == "tool_timeout"
    assert first["error"]["retryable"] is False
    assert attempts == ["created"]
    with closing(sqlite3.connect(db / "crm.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM customers WHERE phone=?", (CUSTOMER["phone"],)).fetchone() == (1,)
    assert write_customer(service)["status"] == "needs_confirmation"
    assert attempts == ["created", "needs_confirmation"]


def test_read_retries_after_transient_transport_failure(workspace, monkeypatch):
    _, service, _ = workspace
    original = MCPClient._once
    attempts = []

    def fail_once(client, tool, arguments):
        attempts.append(tool)
        if len(attempts) == 1:
            return {"error": {"code": "tool_timeout", "message": "Response lost", "retryable": True}}
        return original(client, tool, arguments)

    monkeypatch.setattr(MCPClient, "_once", fail_once)
    result = service.call("crm_mcp", "get_customer", CALLER, sales_run_id(), customer_id="cust_001")
    assert result["customer_id"] == "cust_001"
    assert attempts == ["get_customer"] * 2


@pytest.mark.parametrize("change", ["email", "price"])
def test_changed_quote_inputs_require_new_approval(workspace, monkeypatch, change):
    db, service, approvals = workspace
    first = issue(service)
    assert first["status"] == "waiting_approval"
    if change == "email":
        with closing(sqlite3.connect(db / "crm.db")) as conn, conn:
            conn.execute("UPDATE customers SET email=? WHERE customer_id='cust_001'", ("new@example.test",))
    else:
        updated = catalog()
        updated["prices"]["CF-01"]["unit_price"] = 300000
        monkeypatch.setattr(quote_module, "catalog", lambda: updated)

    approvals.decide(MANAGER, first["approval_id"], "approved")
    retry = issue(service)
    assert retry["status"] == "waiting_approval"
    assert retry["approval_id"] != first["approval_id"]
    assert not (db / "quotes").exists()

    approvals.decide(MANAGER, retry["approval_id"], "approved")
    final = issue(service)
    assert final["status"] == "saved"
    if change == "email":
        assert final["draft"]["to"] == "new@example.test"
    else:
        assert final["total"] == 510000


@pytest.mark.parametrize("field,value", [("role", "staff"), ("status", "inactive"), ("department", "ops")])
def test_current_directory_blocks_stale_manager_session(workspace, field, value):
    db, service, approvals = workspace
    request = issue(service)
    with closing(sqlite3.connect(db / "hr.db")) as conn, conn:
        sql = {
            "role": "UPDATE employees SET role=? WHERE employee_id=?",
            "status": "UPDATE employees SET status=? WHERE employee_id=?",
            "department": "UPDATE employees SET department=? WHERE employee_id=?",
        }[field]
        conn.execute(sql, (value, MANAGER.user_id))
    with pytest.raises(ApprovalServiceError, match="trưởng phòng Sales") as error:
        approvals.decide(MANAGER, request["approval_id"], "approved")
    assert error.value.status_code == 403
    with closing(sqlite3.connect(db / "approvals.db")) as conn:
        row = conn.execute("SELECT status FROM approvals WHERE approval_id=?", (request["approval_id"],)).fetchone()
    assert row == ("pending_approval",)
    assert not (db / "quotes").exists()


def test_quote_retries_reuse_approval_even_with_sku_case_change(workspace):
    db, service, approvals = workspace
    first = issue(service)
    same = issue(service, RAW | {"items": [LINE | {"sku": " cf-01 "}]})
    assert same["approval_id"] == first["approval_id"]
    approvals.decide(MANAGER, first["approval_id"], "approved")
    first_file = issue(service)
    second_file = issue(service)
    assert first_file["filename"] == second_file["filename"]
    assert len(list((db / "quotes").glob("*.docx"))) == 1
    assert len(list((db / "quotes").glob("*.eml"))) == 1


@pytest.mark.parametrize("quantity", [0, -1, 10001, 1.5, True])
def test_invalid_quote_quantity_is_rejected(quantity):
    with pytest.raises(ValidationError):
        QuoteForm.model_validate(RAW | {"items": [LINE | {"quantity": quantity}]})


@pytest.mark.parametrize("discount,approval", [(8, False), (10, False), (11, True), (20, True)])
def test_discount_bounds_and_rounding(discount, approval):
    policy = catalog()
    policy["prices"]["CF-01"]["unit_price"] = 105
    form = QuoteForm.model_validate(RAW | {"items": [LINE | {"quantity": 1}], "discount": discount})
    result = quote_amounts(form, "gold", policy)
    assert result["requires_approval"] is approval
    assert result["discount_amount"] == (105 * discount + 50) // 100


@pytest.mark.parametrize("discount", [7, 21])
def test_discounts_outside_catalog_policy_are_rejected(discount):
    form = QuoteForm.model_validate(RAW | {"discount": discount})
    with pytest.raises(SalesError, match="ngoài chính sách"):
        quote_amounts(form, "gold", catalog())


@pytest.mark.parametrize("terminal", ["rejected", "expired"])
def test_terminal_approval_cannot_save_even_via_mail_mcp(workspace, terminal):
    db, service, approvals = workspace
    pending = issue(service)
    if terminal == "rejected":
        approvals.decide(MANAGER, pending["approval_id"], "rejected")
    else:
        with closing(sqlite3.connect(db / "approvals.db")) as conn, conn:
            conn.execute("UPDATE approvals SET status='expired' WHERE approval_id=?", (pending["approval_id"],))
    assert issue(service)["status"] == terminal
    draft = service.call("mail_mcp", "create_draft", CALLER, sales_run_id(), quote=RAW)
    assert draft["error"]["code"] == "validation_failed"
    assert not (db / "quotes").exists()


def test_missing_email_keeps_quote_and_reports_draft_failure(workspace):
    db, service, _ = workspace
    with closing(sqlite3.connect(db / "crm.db")) as conn, conn:
        conn.execute("UPDATE customers SET email=NULL WHERE customer_id='cust_001'")
    result = issue(service, RAW | {"discount": 10})
    assert result["status"] == "saved"
    assert result["draft"]["error"]["code"] == "validation_failed"
    assert (db / "quotes" / result["filename"]).is_file()
    assert not list((db / "quotes").glob("*.eml"))


def test_mail_does_not_request_approval_when_contact_changes_after_docx(workspace):
    db, service, approvals = workspace
    first = issue(service)
    approvals.decide(MANAGER, first["approval_id"], "approved")
    saved = service.call("sheets_mcp", "save_quote", CALLER, sales_run_id(), quote=RAW)
    assert saved["status"] == "saved"
    with closing(sqlite3.connect(db / "crm.db")) as conn, conn:
        conn.execute("UPDATE customers SET email='changed@example.test' WHERE customer_id='cust_001'")
    draft = service.call("mail_mcp", "create_draft", CALLER, sales_run_id(), quote=RAW)
    assert draft["error"]["code"] == "validation_failed"
    with closing(sqlite3.connect(db / "approvals.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM approvals WHERE kind='sales_quote'").fetchone() == (1,)
    assert not list((db / "quotes").glob("*.eml"))


def test_manager_cannot_approve_own_discount_without_another_manager(workspace):
    db, service, _ = workspace
    result = service.issue(MANAGER, sales_run_id(), QuoteForm.model_validate(RAW))
    assert result["error"]["code"] == "not_found"
    assert not (db / "quotes").exists()
