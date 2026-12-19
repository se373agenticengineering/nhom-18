"""Eval UC-05 qua các MCP server nội bộ với dữ liệu hư cấu."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from opsagent.api.approvals import ApprovalService
from opsagent.core.schemas import Identity
from opsagent.sales.quote import DATA, QuoteForm
from opsagent.sales.service import SalesService, sales_run_id
from scripts.seed import seed


def run_case(case, db_dir, traces):
    seed(output=db_dir)
    fixtures = json.loads((DATA / "customers.json").read_text(encoding="utf-8"))
    with closing(sqlite3.connect(db_dir / "crm.db")) as db, db:
        for i, record in enumerate(fixtures, start=1):
            db.execute(
                "INSERT INTO customers(customer_id,name,phone,email,created_at) VALUES (?,?,?,?,?)",
                (f"party_{i}", record["name"], record["phone"], record["email"], "2026-10-28"),
            )
    service = SalesService(db_dir, traces, audit_path=db_dir / "audit.jsonl")
    caller = Identity.model_validate(case["identity"])
    inputs = case["input"]
    run_id = sales_run_id()
    method = inputs["operation"]
    if method == "update_deal":
        result = service.call("crm_mcp", method, caller, run_id, **inputs["payload"])
    elif method == "quote":
        form = QuoteForm.model_validate(inputs["payload"])
        result = service.issue(caller, run_id, form)
        if inputs.get("approve") and result.get("approval_id"):
            assert result["status"] == "waiting_approval"
            assert not (db_dir / "quotes").exists()
            manager = caller.model_copy(update={"user_id": "emp_006", "role": "manager", "branch": "hq"})
            approvals = ApprovalService(approvals_db=db_dir / "approvals.db", audit_path=db_dir / "audit.jsonl")
            approvals.decide(manager, result["approval_id"], "approved")
            result = service.issue(caller, run_id, form)
    else:
        if method == "unavailable":
            (db_dir / "crm.db").rename(db_dir / "crm-disabled.db")
        result = service.call("crm_mcp", "create_customer", caller, run_id, form=inputs["payload"])
    checks = {}
    expected = case["expected"]
    for key, value in expected.items():
        if key == "customer_count":
            with closing(sqlite3.connect(db_dir / "crm.db")) as db:
                actual = db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        elif key == "error_code":
            actual = result.get("error", {}).get("code")
        elif key == "draft":
            actual = result.get("draft", {}).get("status")
        elif key == "artifact":
            actual = (db_dir / "quotes" / result.get("filename", "missing")).is_file()
        elif key == "unit_price":
            actual = (result.get("lines") or [{}])[0].get("unit_price")
        else:
            actual = result.get(key)
        checks[key] = actual == value
    return checks


def score(case):
    with TemporaryDirectory(prefix="gomoc-uc05-") as tmp:
        root = Path(tmp)
        trace_setting = os.environ.get("UC05_EVAL_TRACE_DIR")
        trace_dir = Path(trace_setting) / case["id"] if trace_setting else root / "traces"
        checks = run_case(case, root / "db", trace_dir)
    return {"passed": all(checks.values()), "scores": checks}
