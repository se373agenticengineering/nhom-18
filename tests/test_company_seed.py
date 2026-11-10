"""Company review regressions, schema integration, local identity and privacy."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from scripts.company_identity import resolve_telegram_identity
from scripts.seed import DATABASES, ROOT, seed


def test_seed_complete_and_repeatable(tmp_path):
    counts = seed(output=tmp_path)
    assert counts["employees"] == 35
    assert counts["departments"] == 6
    assert counts["stocks"] == 48
    assert counts["purchase_orders"] == 3
    assert counts["receipts"] == 2
    before = {n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in DATABASES}
    for filename, tables in DATABASES.items():
        with closing(sqlite3.connect(tmp_path / filename)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            for table in tables:
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == counts[table]
    seed(output=tmp_path)
    assert before == {n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in DATABASES}


@pytest.mark.parametrize(
    "broken",
    [
        "manager",
        "cycle",
        "reference",
        "total",
        "receipt",
        "contact",
        "receipt_po_missing",
        "missing_column",
        "department_manager",
        "employee_status",
        "po_status",
        "customer_tier",
        "invalid_date",
        "future_date",
        "received_by",
        "po_received_status",
        "stock_coverage",
    ],
)
def test_invalid_data_preserves_existing_databases(tmp_path, broken):
    source = tmp_path / "source"
    shutil.copytree(ROOT / "data/company", source)
    output = tmp_path / "db"
    seed(source, output)
    before = {n: (output / n).read_bytes() for n in DATABASES}
    table = {
        "manager": "employees",
        "cycle": "employees",
        "reference": "stocks",
        "total": "purchase_orders",
        "receipt": "receipts",
        "contact": "customers",
        "receipt_po_missing": "receipts",
        "missing_column": "employees",
        "department_manager": "departments",
        "employee_status": "employees",
        "po_status": "purchase_orders",
        "customer_tier": "customers",
        "invalid_date": "receipts",
        "future_date": "purchase_orders",
        "received_by": "receipts",
        "po_received_status": "purchase_orders",
        "stock_coverage": "stocks",
    }[broken]
    path = source / f"{table}.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    if broken == "manager":
        rows[0]["manager_id"] = "missing"
    elif broken == "cycle":
        rows[0]["manager_id"] = "emp_002"
    elif broken == "reference":
        rows[0]["sku"] = "missing"
    elif broken == "total":
        rows[0]["total_amount"] += 1
    elif broken == "receipt":
        lines = json.loads(rows[0]["items_json"])
        lines[0]["qty"] = 999
        rows[0]["items_json"] = json.dumps(lines)
    elif broken == "contact":
        rows[0]["email"] = "someone@real-domain.com"
    elif broken == "receipt_po_missing":
        rows[0]["po_no"] = "missing"
    elif broken == "missing_column":
        del rows[0]["email"]
    elif broken == "department_manager":
        rows[0]["manager_id"] = "emp_004"
    elif broken == "employee_status":
        rows[0]["status"] = "unknown"
    elif broken == "po_status":
        rows[0]["status"] = "unknown"
    elif broken == "customer_tier":
        rows[0]["tier"] = "unknown"
    elif broken == "invalid_date":
        rows[0]["receipt_date"] = "2026-13-01"
    elif broken == "future_date":
        rows[0]["order_date"] = "2027-01-01"
    elif broken == "received_by":
        rows[0]["received_by"] = "emp_012"
    elif broken == "po_received_status":
        rows[0]["status"] = "open"
    elif broken == "stock_coverage":
        rows.pop()
    path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError):
        seed(source, output)
    assert before == {n: (output / n).read_bytes() for n in DATABASES}


def test_cli_from_another_directory_and_local_mapping_ignored(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/seed.py"), "--output", str(tmp_path / "db")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["employees"] == 35
    result = subprocess.run(
        ["git", "check-ignore", "data/company/telegram_mapping.local.json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "telegram_mapping.local.json" in result.stdout


def test_example_mapping_resolves_identity_and_trusts_source_role():
    identity = resolve_telegram_identity(
        "REPLACE_WITH_TELEGRAM_USER_ID", ROOT / "data/company/telegram_mapping.example.json"
    )
    assert identity == {
        "user_id": "emp_003",
        "department": "hr",
        "role": "staff",
        "branch": "hq",
        "channel": "telegram",
        "channel_user_id": "REPLACE_WITH_TELEGRAM_USER_ID",
    }
    with pytest.raises(ValueError):
        resolve_telegram_identity("unknown", ROOT / "data/company/telegram_mapping.example.json")


def test_stale_database_warned_without_deleting_user_data(tmp_path):
    stale = tmp_path / "stale.db"
    stale.write_bytes(b"keep this file")
    with pytest.warns(UserWarning, match="stale.db"):
        seed(output=tmp_path)
    assert stale.read_bytes() == b"keep this file"


def test_vietnamese_fixture_text_is_preserved():
    source = ROOT / "data/company"
    for path in [*source.glob("*.json"), source / "README.md"]:
        text = path.read_text(encoding="utf-8")
        assert "\ufffd" not in text, path.name
        assert "\u00c3" not in text, path.name
    employees = json.loads((source / "employees.json").read_text(encoding="utf-8"))
    assert employees[0]["name"] == "Nh\u00e2n v\u1eadt An M\u1ed9c"


@pytest.mark.parametrize("table", ["purchase_orders", "receipts"])
@pytest.mark.parametrize(
    "broken",
    [
        "missing_field",
        "null",
        "wrong_type",
        "non_object",
        "invalid_json",
        "string_quantity",
        "boolean_quantity",
        "nan_quantity",
        "infinite_quantity",
        "unknown_sku",
        "negative_price",
    ],
)
def test_invalid_embedded_procurement_preserves_databases(tmp_path, table, broken):
    source = tmp_path / "source"
    shutil.copytree(ROOT / "data/company", source)
    output = tmp_path / "db"
    seed(source, output)
    before = {name: (output / name).read_bytes() for name in DATABASES}
    path = source / f"{table}.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    lines = json.loads(rows[0]["items_json"])
    if broken == "missing_field":
        del lines[0]["price" if table == "purchase_orders" else "qty"]
    elif broken == "null":
        lines = None
    elif broken == "wrong_type":
        lines = {"sku": "coffee_beans_robusta", "qty": 1}
    elif broken == "non_object":
        lines = [42]
    elif broken == "string_quantity":
        lines[0]["qty"] = "100"
    elif broken == "boolean_quantity":
        lines[0]["qty"] = True
    elif broken == "nan_quantity":
        lines[0]["qty"] = float("nan")
    elif broken == "infinite_quantity":
        lines[0]["qty"] = float("inf")
    elif broken == "unknown_sku":
        lines[0]["sku"] = "missing"
    elif broken == "negative_price":
        # Receipts do not accept a price field; PO prices cannot be negative.
        lines[0]["price"] = -1
    rows[0]["items_json"] = "{" if broken == "invalid_json" else json.dumps(lines)
    path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError):
        seed(source, output)
    assert before == {name: (output / name).read_bytes() for name in DATABASES}
