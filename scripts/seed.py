"""Load the fictional company fixtures into deterministic SQLite databases.

Validate the complete dataset before replacing any output. No Telegram identities
are loaded: mappings remain local and are outside the company seed contract.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Column definitions are fixed code, never inferred from fixture input.
TABLES = {
    "company": "company_id TEXT PRIMARY KEY, name TEXT NOT NULL, fictional INTEGER NOT NULL CHECK(fictional=1), as_of TEXT NOT NULL, currency TEXT NOT NULL, contact_email TEXT NOT NULL",
    "branches": "branch_id TEXT PRIMARY KEY, name TEXT NOT NULL",
    "departments": "department_id TEXT PRIMARY KEY, name TEXT NOT NULL, manager_id TEXT NOT NULL REFERENCES employees(employee_id)",
    "employees": "employee_id TEXT PRIMARY KEY, name TEXT NOT NULL, department TEXT NOT NULL REFERENCES departments(department_id), role TEXT NOT NULL CHECK(role IN ('staff','manager','director','admin')), branch TEXT NOT NULL REFERENCES branches(branch_id), manager_id TEXT REFERENCES employees(employee_id), email TEXT NOT NULL UNIQUE, status TEXT NOT NULL, joined_date TEXT NOT NULL",
    "items": "sku TEXT PRIMARY KEY, name TEXT NOT NULL, unit TEXT NOT NULL, unit_cost INTEGER NOT NULL CHECK(unit_cost>=0), min_stock INTEGER NOT NULL CHECK(min_stock>=0)",
    "products": "product_id TEXT PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price>=0)",
    "suppliers": "supplier_id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE",
    "customers": "customer_id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE, tier TEXT NOT NULL, points INTEGER NOT NULL CHECK(points>=0)",
    "stocks": "sku TEXT NOT NULL REFERENCES items(sku), branch TEXT NOT NULL REFERENCES branches(branch_id), quantity INTEGER NOT NULL CHECK(quantity>=0), updated_at TEXT NOT NULL, PRIMARY KEY(sku,branch)",
    "purchase_orders": "po_no TEXT PRIMARY KEY, supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id), branch TEXT NOT NULL REFERENCES branches(branch_id), order_date TEXT NOT NULL, status TEXT NOT NULL, total_amount INTEGER NOT NULL CHECK(total_amount>=0)",
    "purchase_order_lines": "po_no TEXT NOT NULL REFERENCES purchase_orders(po_no), sku TEXT NOT NULL REFERENCES items(sku), quantity INTEGER NOT NULL CHECK(quantity>0), unit_price INTEGER NOT NULL CHECK(unit_price>=0), PRIMARY KEY(po_no,sku)",
    "goods_receipts": "receipt_no TEXT PRIMARY KEY, po_no TEXT NOT NULL REFERENCES purchase_orders(po_no), branch TEXT NOT NULL REFERENCES branches(branch_id), received_date TEXT NOT NULL, received_by TEXT NOT NULL REFERENCES employees(employee_id)",
    "goods_receipt_lines": "receipt_no TEXT NOT NULL REFERENCES goods_receipts(receipt_no), sku TEXT NOT NULL REFERENCES items(sku), quantity INTEGER NOT NULL CHECK(quantity>0), PRIMARY KEY(receipt_no,sku)",
}
DATABASES = {
    "hr.db": ("company", "branches", "departments", "employees"),
    "inventory.db": ("branches", "items", "products", "stocks"),
    # Reference snapshots make each SQLite file independently FK-valid.
    "ledger.db": (
        "company",
        "branches",
        "departments",
        "employees",
        "items",
        "suppliers",
        "purchase_orders",
        "purchase_order_lines",
        "goods_receipts",
        "goods_receipt_lines",
    ),
    "crm.db": ("customers",),
}


def load_data(source: Path) -> dict[str, list[dict]]:
    data = {}
    for table in TABLES:
        value = json.loads((source / f"{table}.json").read_text(encoding="utf-8"))
        rows = [value] if table == "company" else value
        if (
            not isinstance(rows, list)
            or not rows
            or not all(isinstance(r, dict) for r in rows)
        ):
            raise ValueError(f"{table}: expected nonempty records")
        data[table] = rows
    employees = {r["employee_id"]: r for r in data["employees"]}
    for employee in employees.values():
        seen = {employee["employee_id"]}
        manager = employee["manager_id"]
        while manager is not None:
            if manager not in employees or manager in seen:
                raise ValueError("Invalid or cyclic employee management hierarchy")
            seen.add(manager)
            manager = employees[manager]["manager_id"]
    for table in ("employees", "suppliers", "customers"):
        if any(not r["email"].endswith(".example") for r in data[table]):
            raise ValueError("Fixture contacts must use reserved .example domains")
    for order in data["purchase_orders"]:
        lines = [
            r for r in data["purchase_order_lines"] if r["po_no"] == order["po_no"]
        ]
        if (
            not lines
            or sum(r["quantity"] * r["unit_price"] for r in lines)
            != order["total_amount"]
        ):
            raise ValueError("Purchase order total does not match its lines")
    orders = {r["po_no"]: r for r in data["purchase_orders"]}
    received = {}
    for receipt in data["goods_receipts"]:
        order = orders[receipt["po_no"]]
        if (
            receipt["branch"] != order["branch"]
            or receipt["received_date"] < order["order_date"]
        ):
            raise ValueError("Receipt branch/date does not match purchase order")
        lines = [
            r
            for r in data["goods_receipt_lines"]
            if r["receipt_no"] == receipt["receipt_no"]
        ]
        if not lines:
            raise ValueError("Receipt has no lines")
        for line in lines:
            key = (receipt["po_no"], line["sku"])
            received[key] = received.get(key, 0) + line["quantity"]
    ordered = {
        (r["po_no"], r["sku"]): r["quantity"] for r in data["purchase_order_lines"]
    }
    if any(key not in ordered or qty > ordered[key] for key, qty in received.items()):
        raise ValueError("Receipt exceeds ordered quantity or contains unordered item")
    # Full schema validates all cross-file references before any disk writes.
    with closing(sqlite3.connect(":memory:")) as conn:
        populate(conn, data, tuple(TABLES))
    return data


def populate(conn: sqlite3.Connection, data: dict, tables: tuple[str, ...]) -> None:
    for table in tables:
        conn.execute(f"CREATE TABLE {table} ({TABLES[table]})")
    for table in tables:
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        for row in data[table]:
            if set(row) != set(columns):
                raise ValueError(f"{table}: unexpected or missing columns")
            placeholders = ",".join("?" for _ in columns)
            conn.execute(
                f"INSERT INTO {table} VALUES ({placeholders})",
                [row[c] for c in columns],
            )
    errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if errors:
        raise ValueError(f"Invalid fixture references: {errors}")
    conn.commit()


def seed(
    source: Path = ROOT / "data/company", output: Path = ROOT / "var"
) -> dict[str, int]:
    data = load_data(source)
    output.mkdir(parents=True, exist_ok=True)
    for filename, tables in DATABASES.items():
        target = output / filename
        temporary = output / f"{filename}.tmp"
        try:
            if temporary.exists():
                temporary.unlink()
            with closing(sqlite3.connect(temporary)) as conn:
                populate(conn, data, tables)
            temporary.replace(target)
        finally:
            if temporary.exists():
                temporary.unlink()
    return {name: len(rows) for name, rows in data.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "data/company")
    parser.add_argument("--output", type=Path, default=ROOT / "var")
    args = parser.parse_args()
    print(json.dumps(seed(args.source, args.output), sort_keys=True))


if __name__ == "__main__":
    main()
