"""Ca biên UC-05 trên SQLite và transport MCP thật."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email import policy
from email.parser import BytesParser
from io import BytesIO
from threading import Barrier
from xml.etree import ElementTree
from zipfile import ZipFile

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


def test_landline_country_code_matches_local_number(workspace):
    _, service, _ = workspace
    international = "+84 24 1234 5678"
    local = "02412345678"
    created = write_customer(service, CUSTOMER | {"phone": international})
    assert created["status"] == "created"
    duplicate = write_customer(service, CUSTOMER | {"phone": local})
    assert duplicate["phone_conflict"] is True
    for phone in (international, local):
        result = service.call("crm_mcp", "search_customer", CALLER, sales_run_id(), query=phone)
        assert any(row["customer_id"] == created["customer_id"] for row in result["customers"])


def test_quote_docx_and_email_attachment_contain_valid_xml(workspace):
    db, service, _ = workspace
    created = write_customer(service, CUSTOMER | {"name": "Đại lý Hoa\x01 Gỗ"})
    result = issue(service, RAW | {"customer_id": created["customer_id"], "discount": 0})
    assert result["status"] == "saved"
    quote_dir = db / "quotes"
    docx_bytes = (quote_dir / result["filename"]).read_bytes()
    email = BytesParser(policy=policy.default).parsebytes(next(quote_dir.glob("*.eml")).read_bytes())
    assert [part.get_payload(decode=True) for part in email.iter_attachments()] == [docx_bytes]
    with ZipFile(BytesIO(docx_bytes)) as archive:
        document = ElementTree.fromstring(archive.read("word/document.xml"))
    assert "Đại lý Hoa Gỗ" in "".join(document.itertext())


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


def test_sole_sales_manager_discount_goes_to_director(workspace):
    """T10: trưởng phòng Sales duy nhất lập báo giá giảm trên 10% thì giám đốc duyệt, không tự duyệt."""
    _, service, approvals = workspace
    director = MANAGER.model_copy(update={"user_id": "emp_001", "department": "ops", "role": "director"})
    result = service.issue(MANAGER, sales_run_id(), QuoteForm.model_validate(RAW))
    assert result["status"] == "waiting_approval", result
    assert approvals.get_approval(director, result["approval_id"])["approver_user_id"] == "emp_001"
    with pytest.raises(ApprovalServiceError):
        approvals.decide(MANAGER, result["approval_id"], "approved")
    approvals.decide(director, result["approval_id"], "approved")
    assert service.issue(MANAGER, sales_run_id(), QuoteForm.model_validate(RAW))["status"] == "saved"


def test_confirm_distinct_customer_after_reviewing_all_name_matches(workspace):
    _, service, _ = workspace
    first = write_customer(service)
    second = CUSTOMER | {"phone": "0900000589"}
    candidates = write_customer(service, second)
    assert candidates["status"] == "needs_confirmation"
    assert candidates["phone_conflict"] is False
    assert write_customer(service, second | {"acknowledged": ["wrong-id"]})["status"] == "needs_confirmation"
    confirmed = write_customer(service, second | {"acknowledged": [first["customer_id"]]})
    assert confirmed["status"] == "created"
    duplicate = write_customer(service, second | {"acknowledged": [confirmed["customer_id"], first["customer_id"]]})
    assert duplicate["status"] == "needs_confirmation"
    assert duplicate["phone_conflict"] is True


def test_resubmitting_quote_reassigns_ineligible_approver(workspace):
    db, service, approvals = workspace
    pending = issue(service)
    successor = MANAGER.model_copy(update={"user_id": "emp_016", "branch": "q3"})
    with closing(sqlite3.connect(db / "hr.db")) as conn, conn:
        conn.execute("UPDATE employees SET role='staff' WHERE employee_id=?", (MANAGER.user_id,))
        conn.execute("UPDATE employees SET department='sales',role='manager' WHERE employee_id=?", (successor.user_id,))
    again = issue(service)
    assert again["approval_id"] == pending["approval_id"]
    with pytest.raises(ApprovalServiceError):
        approvals.decide(MANAGER, pending["approval_id"], "approved")
    approvals.decide(successor, pending["approval_id"], "approved")
    assert issue(service)["status"] == "saved"
    assert "reassign" in (db.parent / "audit.jsonl").read_text(encoding="utf8")


def test_sales_tool_permissions_match_tier_one(workspace):
    from opsagent.mcp.crm_mcp import CrmTools
    from opsagent.policy.engine import get_engine
    from opsagent.policy.hooks import check_tool

    db, service, _ = workspace
    for user in (CALLER.model_copy(update={"role": "admin"}), CALLER.model_copy(update={"department": "marketing"})):
        rule = get_engine().actions["sales.preview_quote"]
        assert not get_engine().check(user, rule.resource, rule.action).allowed
        assert not check_tool(user, "sales", "crm_mcp.get_customer", run_id="denied", write_audit=False).allowed
        direct = CrmTools(db).call("get_customer", user, customer_id="cust_001")
        assert direct["error"]["code"] == "policy_denied"
        assert service.preview(user, sales_run_id(), RAW)["error"]["code"] == "policy_denied"
    assert service.preview(CALLER, sales_run_id(), RAW)["total"] == 408000


def test_direct_mcp_writes_never_report_retryable_db_or_file_errors(workspace, monkeypatch):
    from opsagent.mcp import sales_mcp
    from opsagent.mcp.crm_mcp import CrmTools

    db, _, _ = workspace

    def fail_db(*_args, **_kwargs):
        raise sqlite3.OperationalError("simulated DB I/O")

    def fail_file(*_args, **_kwargs):
        raise OSError("simulated file I/O")

    tools = CrmTools(db, audit_path=db.parent / "audit.jsonl")
    monkeypatch.setattr(tools, "_dispatch", fail_db)
    assert tools.call("create_customer", CALLER, form=CUSTOMER)["error"]["retryable"] is False
    args = CALLER.model_dump(), "sheets_mcp.save_quote", sales_run_id()
    for operation in (fail_db, fail_file):
        assert (
            sales_mcp.sales_call(operation, *args, audit_path=db.parent / "audit.jsonl")["error"]["retryable"] is False
        )


def test_saved_quote_and_mail_draft_emit_audit_without_recipient(workspace):
    import json

    db, service, _ = workspace
    result = issue(service, RAW | {"discount": 10})
    assert result["draft"]["status"] == "draft"
    rows = [json.loads(line) for line in (db.parent / "audit.jsonl").read_text(encoding="utf8").splitlines()]
    for tool in ("sheets_mcp.save_quote", "mail_mcp.create_draft"):
        item = next(row for row in rows if row["tool"] == tool and row["decision"] == "allow")
        assert item["action"] == "write"
        assert result["quote_id"] in item["reason"]
        assert result["draft"]["to"] not in item["reason"]


def test_invalid_customer_form_keeps_personal_data_out_of_trace_and_audit(workspace):
    db, service, _ = workspace
    for form in (CUSTOMER | {"phone": "0912345"}, CUSTOMER | {"email": "lienhe@example.test" + "x" * 260}):
        result = write_customer(service, form)
        assert result["error"]["code"] == "validation_failed"
        assert result["error"]["message"] == "Dữ liệu khách hàng không hợp lệ."
    files = [*(db.parent / "traces").rglob("*.jsonl"), db.parent / "audit.jsonl"]
    written = "".join(path.read_text(encoding="utf8") for path in files)
    assert "crm_mcp.create_customer" in written
    for value in (CUSTOMER["name"], "0912345", "lienhe@example.test", "input_value"):
        assert value not in written


def test_quote_saved_through_mcp_tool_records_its_owner(workspace, monkeypatch):
    from opsagent.mcp import sales_mcp

    db, service, _ = workspace
    raw = RAW | {"discount": 10}
    original = sales_mcp.save_file

    def fail_owner(folder, filename, content):
        if filename.endswith(".owner"):
            raise OSError("simulated file I/O")
        return original(folder, filename, content)

    monkeypatch.setattr(sales_mcp, "save_file", fail_owner)
    failed = service.call("sheets_mcp", "save_quote", CALLER, sales_run_id(), quote=raw)
    assert failed["error"]["code"] == "tool_error"
    assert not list((db / "quotes").glob("*.docx"))

    monkeypatch.setattr(sales_mcp, "save_file", original)
    saved = service.call("sheets_mcp", "save_quote", CALLER, sales_run_id(), quote=raw)
    assert saved["status"] == "saved"
    assert (db / "quotes" / (saved["quote_id"] + ".owner")).read_text(encoding="utf8") == CALLER.user_id


@pytest.mark.parametrize("error", [sqlite3.IntegrityError, sqlite3.DatabaseError])
def test_any_sqlite_error_returns_tool_error_and_is_audited(workspace, monkeypatch, error):
    from opsagent.mcp import sales_mcp
    from opsagent.mcp.crm_mcp import CrmTools

    db, _, _ = workspace
    audit = db.parent / "audit.jsonl"

    def fail(*_args, **_kwargs):
        raise error("simulated")

    result = sales_mcp.sales_call(fail, CALLER.model_dump(), "sheets_mcp.save_quote", "run_sqlite", audit_path=audit)
    assert result["error"]["code"] == "tool_error"
    tools = CrmTools(db, audit_path=audit)
    monkeypatch.setattr(tools, "_dispatch", fail)
    assert tools.call("create_customer", CALLER, form=CUSTOMER)["error"]["code"] == "tool_error"
    rows = audit.read_text(encoding="utf8")
    assert "sheets_mcp.save_quote" in rows and "crm_mcp.create_customer" in rows


def test_sales_agent_cannot_call_unapproved_write_tools():
    from pathlib import Path

    import yaml

    from opsagent.policy.engine import get_engine

    root = Path(__file__).resolve().parents[2]
    config = yaml.safe_load((root / "agents" / "sales" / "agent.yaml").read_text(encoding="utf8"))
    mapped = get_engine().tools
    writes = {tool for tool in config["tools"] if tool in mapped and mapped[tool].action == "write"}
    assert writes == set(config["approval_tools"])


def test_chat_and_action_previews_use_configured_trace_and_audit(workspace, tmp_path, monkeypatch):
    from opsagent.api.demo_agent import _default_sales_handler
    from opsagent.api.workspace_routes import build_executor
    from opsagent.core.schemas import Subtask

    db, _, _ = workspace
    monkeypatch.setenv("OPSAGENT_TRACE_DIR", str(tmp_path / "default-traces"))
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "default-audit"))
    audit, traces = tmp_path / "custom-audit.jsonl", tmp_path / "custom-traces"
    subtask = Subtask(id="t1", department="sales", action="preview_quote", inputs=RAW)
    handler = _default_sales_handler(db, audit, traces)
    assert handler(subtask, CALLER).status == "done"
    assert any("sheets_mcp.get_price" in path.read_text(encoding="utf8") for path in traces.rglob("*.jsonl"))
    assert handler(subtask, CALLER.model_copy(update={"department": "marketing"})).status == "failed"
    assert "crm_mcp.get_customer" in audit.read_text(encoding="utf8")
    assert not (tmp_path / "default-traces").exists()
    assert not (tmp_path / "default-audit").exists()

    spans = len(list(traces.rglob("*.jsonl")))
    executor = build_executor(db, trace_root=traces, audit_path=audit)
    assert executor.run(CALLER, "sales.preview_quote", RAW).status == "done"
    assert len(list(traces.rglob("*.jsonl"))) == spans + 1
    assert not (tmp_path / "default-traces").exists()
    assert not (tmp_path / "default-audit").exists()
