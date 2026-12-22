"""Validate one JSON company source and seed the five shared SQLite databases."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sqlite3
import warnings
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from scripts.company_schema import DATABASES, SCHEMA
    from scripts.demo_data import build as build_demo
    from scripts.demo_data import insert_deals
except ModuleNotFoundError:  # Direct execution from another working directory.
    from company_schema import DATABASES, SCHEMA
    from demo_data import build as build_demo
    from demo_data import insert_deals

ROOT = Path(__file__).resolve().parents[1]
VN_TZ = timezone(timedelta(hours=7))
TABLES = SCHEMA  # Compatibility for callers enumerating the source tables.


def get_anchor_date() -> date:
    try:
        return date.fromisoformat(os.getenv("OPSAGENT_TODAY") or "2026-10-28")
    except ValueError as exc:
        raise ValueError("OPSAGENT_TODAY có định dạng ngày không hợp lệ") from exc


def populate(conn, data, tables):
    for table in tables:
        conn.execute(SCHEMA[table])
    for table in tables:
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        for row in data[table]:
            if table == "stock_requests":
                row = {
                    **dict(
                        source_branch="kho_go_vap",
                        approval_status="pending_approval",
                        emergency=0,
                        needs_explanation=0,
                        warehouse_user_id=None,
                        driver_user_id=None,
                        assignment_id=None,
                        received_quantity=None,
                        discrepancy_reason=None,
                        handed_over_at=None,
                        picked_up_at=None,
                        delivered_at=None,
                        received_at=None,
                        received_by=None,
                        reset_by=None,
                        reset_at=None,
                        reset_reason=None,
                    ),
                    **row,
                }
            if set(row) != set(columns):
                raise ValueError(f"{table}: unexpected or missing columns")
            conn.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", [row[c] for c in columns])
    if conn.execute("PRAGMA foreign_key_check").fetchall():
        raise ValueError("Invalid fixture references")
    conn.commit()


def procurement_lines(raw, *, kind, skus):
    """Validate embedded procurement JSON before any business-rule arithmetic."""
    try:
        lines = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"{kind}: items_json must be valid JSON") from exc
    if not isinstance(lines, list) or not lines:
        raise ValueError(f"{kind}: items_json must be a nonempty list")
    required = {"sku", "qty", "price"} if kind == "purchase_order" else {"sku", "qty"}
    allowed = required | ({"name", "amount"} if kind == "purchase_order" else {"status"})
    seen = set()
    for line in lines:
        if not isinstance(line, dict) or not required <= line.keys() or not line.keys() <= allowed:
            raise ValueError(f"{kind}: invalid or missing line fields")
        sku = line["sku"]
        if not isinstance(sku, str) or sku not in skus or sku in seen:
            raise ValueError(f"{kind}: unknown or duplicate line SKU")
        seen.add(sku)
        numeric_fields = {"qty", "price", "amount"} & line.keys()
        for field in numeric_fields:
            value = line[field]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or (isinstance(value, float) and not math.isfinite(value))
                or (value <= 0 if field == "qty" else value < 0)
            ):
                raise ValueError(f"{kind}: invalid finite numeric {field}")
        if "amount" in line and line["amount"] != line["qty"] * line["price"]:
            raise ValueError(f"{kind}: line amount mismatch")
        if any(not isinstance(line[field], str) for field in {"name", "status"} & line.keys()):
            raise ValueError(f"{kind}: descriptive line fields must be strings")
    return lines


def load_data(source):
    data = {table: json.loads((source / f"{table}.json").read_text(encoding="utf-8")) for table in SCHEMA}
    required = {
        "company",
        "branches",
        "departments",
        "employees",
        "items",
        "stocks",
        "purchase_orders",
        "receipts",
        "suppliers",
        "customers",
    }
    for table, rows in data.items():
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"{table}: expected a list of records")
        if table in required and not rows:
            raise ValueError(f"{table}: records must not be empty")
    if len(data["company"]) != 1:
        raise ValueError("Expected exactly one company")
    # Validate shape and constraints BEFORE dereferencing any field.
    with closing(sqlite3.connect(":memory:")) as conn:
        try:
            populate(conn, data, tuple(SCHEMA))
        except (sqlite3.Error, TypeError, KeyError) as exc:
            raise ValueError(f"Invalid fixture: {exc}") from exc
    company = data["company"][0]
    as_of = date.fromisoformat(company["as_of"])
    for table, columns in {
        "employees": ("joined_date",),
        "purchase_orders": ("order_date",),
        "receipts": ("receipt_date",),
        "invoices": ("invoice_date",),
        "customers": ("created_at",),
    }.items():
        for row in data[table]:
            for col in columns:
                raw = row[col]
                parsed = date.fromisoformat(raw)
                if raw != parsed.isoformat() or parsed > as_of:
                    raise ValueError(f"{table}.{col}: invalid/future date")
    employees = {r["employee_id"]: r for r in data["employees"]}
    for e in employees.values():
        manager = e["manager_id"]
        seen = {e["employee_id"]}
        while manager:
            if manager not in employees or manager in seen:
                raise ValueError("Invalid/cyclic management hierarchy")
            seen.add(manager)
            manager = employees[manager]["manager_id"]
        if e["telegram_id"] is not None:
            raise ValueError("Telegram IDs belong only in ignored local mapping")
    for department in data["departments"]:
        manager = employees.get(department["manager_id"])
        if not manager or manager["department"] != department["department_id"]:
            raise ValueError("Department manager belongs to another department")
    for table in ("employees", "suppliers", "customers"):
        for row in data[table]:
            domain = row["email"].split("@")[-1]
            if not (domain.endswith(".example") or domain == "example.com"):
                raise ValueError("Fixture contacts must use reserved example domains")
    locations = {r["branch_id"] for r in data["branches"]} - {"hq"}
    expected = {(r["sku"], b) for r in data["items"] for b in locations}
    if {(r["sku"], r["branch"]) for r in data["stocks"]} != expected:
        raise ValueError("Each item needs stock at all six inventory locations")
    orders = {r["po_no"]: r for r in data["purchase_orders"]}
    received = {}
    skus = {r["sku"] for r in data["items"]}
    order_lines = {}
    for order in orders.values():
        lines = procurement_lines(order["items_json"], kind="purchase_order", skus=skus)
        order_lines[order["po_no"]] = lines
        if not lines or sum(r["qty"] * r["price"] for r in lines) != order["total_amount"]:
            raise ValueError("Purchase order total mismatch")
    for receipt in data["receipts"]:
        order = orders.get(receipt["po_no"])
        if not order or receipt["receipt_date"] < order["order_date"] or receipt["branch"] != order["branch"]:
            raise ValueError("Receipt PO/branch/date mismatch")
        recipient = employees.get(receipt["received_by"])
        if not recipient or recipient["branch"] not in (receipt["branch"], "kho_go_vap"):
            raise ValueError("Recipient must belong to receiving branch or warehouse")
        lines = procurement_lines(receipt["items_json"], kind="receipt", skus=skus)
        for line in lines:
            key = (receipt["po_no"], line["sku"])
            received[key] = received.get(key, 0) + line["qty"]
    ordered = {(r["po_no"], line["sku"]): line["qty"] for r in orders.values() for line in order_lines[r["po_no"]]}
    if any(k not in ordered or q > ordered[k] for k, q in received.items()):
        raise ValueError("Receipt exceeds order or contains unordered item")
    for order in orders.values():
        keys = [k for k in ordered if k[0] == order["po_no"]]
        expected_status = (
            "received"
            if all(received.get(k, 0) == ordered[k] for k in keys)
            else ("partial" if any(received.get(k, 0) for k in keys) else "open")
        )
        if order["status"] != expected_status:
            raise ValueError("PO status does not match received quantities")
    return data


def seed(source=None, output=None, *, demo=False, today=None):
    """Nạp fixture gốc; `demo=True` nạp bộ trình diễn sinh theo ngày `today` (mặc định hôm nay, giờ Việt Nam)."""
    anchor = get_anchor_date()
    if source is None:
        source = Path(os.getenv("COMPANY_DATA_DIR", ROOT / "data/company"))
        if not source.is_absolute():
            source = ROOT / source
    source = Path(source)
    output = Path(output or os.getenv("DB_DIR", ROOT / "var"))
    data = load_data(source)
    extras = None
    if demo:
        fixed = os.getenv("OPSAGENT_TODAY")
        data, extras = build_demo(data, today or (anchor if fixed else datetime.now(VN_TZ).date()))
    elif os.getenv("OPSAGENT_TODAY") and anchor.isoformat() != data["company"][0]["as_of"]:
        raise ValueError("OPSAGENT_TODAY must match company.as_of for fixed JSON fixtures")
    output.mkdir(parents=True, exist_ok=True)
    stale = sorted(p.name for p in output.glob("*.db") if p.name not in DATABASES)
    if stale:
        warnings.warn(f"Unmanaged database files retained: {', '.join(stale)}", UserWarning, stacklevel=2)
    # Stage every database before replacing the existing set.
    staged = []
    try:
        for filename, tables in DATABASES.items():
            temporary = output / f"{filename}.tmp"
            staged.append((temporary, output / filename))
            temporary.unlink(missing_ok=True)
            with closing(sqlite3.connect(temporary)) as conn:
                populate(conn, data, tables)
                if extras is not None and filename == "crm.db":
                    insert_deals(conn, extras["deals"])
        for temporary, target in staged:
            temporary.replace(target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
    return {name: len(rows) for name, rows in data.items()}


def compute_db_hashes(db_dir=None, method="content"):
    output = Path(db_dir or os.getenv("DB_DIR", ROOT / "var"))
    result = {}
    for filename in DATABASES:
        path = output / filename
        if path.exists():
            if method == "content":
                with closing(sqlite3.connect(path)) as conn:
                    payload = "\n".join(conn.iterdump()).encode()
            elif method == "bytes":
                payload = path.read_bytes()
            else:
                raise ValueError("Unknown hash method")
            result[filename] = hashlib.sha256(payload).hexdigest()
    return result


def main(db_dir=None, data_dir=None):
    return seed(source=data_dir, output=db_dir)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--demo", action="store_true", help="Nạp bộ dữ liệu trình diễn tính tới hôm nay")
    args = parser.parse_args()
    print(json.dumps(seed(args.source, args.output, demo=args.demo), sort_keys=True))
