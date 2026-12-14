"""Nâng cấp DB đã seed, giữ dữ liệu; chạy sau khi sao lưu thư mục var."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from opsagent.stock_transfers import StockTransfers
from scripts.company_schema import SCHEMA


def upgrade(data_dir):
    data_dir = Path(data_dir)
    for filename in ("hr.db", "inventory.db", "ledger.db"):
        path = data_dir / filename
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path)) as conn:
            row = conn.execute("SELECT sql FROM sqlite_master WHERE name='employees'").fetchone()
            if row and "'driver'" not in row[0]:
                conn.execute("PRAGMA foreign_keys=OFF")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(SCHEMA["employees"].replace("CREATE TABLE employees", "CREATE TABLE employees_new"))
                    columns = [r[1] for r in conn.execute("PRAGMA table_info(employees)")]
                    names = ",".join(columns)
                    conn.execute(f"INSERT INTO employees_new ({names}) SELECT {names} FROM employees")
                    conn.execute("DROP TABLE employees")
                    conn.execute("ALTER TABLE employees_new RENAME TO employees")
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        with closing(sqlite3.connect(path)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='employees'").fetchone():
                driver = next(
                    e
                    for e in json.loads(
                        (Path(__file__).resolve().parents[1] / "data/company/employees.json").read_text(
                            encoding="utf-8"
                        )
                    )
                    if e["role"] == "driver"
                )
                keys = list(driver)
                conn.execute(
                    f"INSERT OR IGNORE INTO employees ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                    [driver[k] for k in keys],
                )
                conn.commit()
    with StockTransfers(data_dir).connect():
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="var")
    upgrade(parser.parse_args().data_dir)
