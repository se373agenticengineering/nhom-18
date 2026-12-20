"""Kiểm thử script khởi tạo dữ liệu khi chạy Docker (`scripts.docker_init`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from scripts.docker_init import ensure_runtime_data


def test_docker_init_seeds_fresh_dir_and_ingests_kb(tmp_path, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "hash")
    db_dir = tmp_path / "var"

    result = ensure_runtime_data(db_dir=db_dir)

    assert result["db_action"] == "full_seed"
    assert (db_dir / "hr.db").is_file()
    assert (db_dir / "ledger.db").is_file()
    assert int(result["kb"]["documents"]) >= 20  # noqa: PLR2004

    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        legacy = conn.execute("SELECT 1 FROM suppliers WHERE bank_account LIKE 'FICTIONAL-%' LIMIT 1").fetchone()
    assert legacy is None


def test_docker_init_upgrades_legacy_ledger_without_touching_hr_db(tmp_path, monkeypatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "hash")
    db_dir = tmp_path / "var"
    ensure_runtime_data(db_dir=db_dir)

    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        conn.execute("UPDATE employees SET telegram_id = 'tg_keep_me' WHERE employee_id = 'emp_007'")
        conn.commit()
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = 'FICTIONAL-0000000001' WHERE tax_code = '0000000001'")
        conn.commit()

    result = ensure_runtime_data(db_dir=db_dir)

    assert result["db_action"] == "reseed_ledger"
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        row = conn.execute("SELECT bank_account FROM suppliers WHERE tax_code = '0000000001'").fetchone()
    assert row is not None and not str(row[0]).startswith("FICTIONAL-")

    with closing(sqlite3.connect(db_dir / "hr.db")) as conn:
        tg = conn.execute("SELECT telegram_id FROM employees WHERE employee_id = 'emp_007'").fetchone()
    assert tg == ("tg_keep_me",)
