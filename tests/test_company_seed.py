"""Verify issue #20 fixture integrity, privacy boundary and seed repeatability."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from scripts.seed import DATABASES, ROOT, seed


def test_seed_complete_and_repeatable(tmp_path):
    counts = seed(output=tmp_path)
    assert counts["employees"] == 35
    assert counts["departments"] == 6
    assert counts["stocks"] == 36
    assert counts["purchase_orders"] == counts["goods_receipts"] == 6
    hashes = {
        n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in DATABASES
    }
    for filename, tables in DATABASES.items():
        with closing(sqlite3.connect(tmp_path / filename)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            for table in tables:
                assert (
                    conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    == counts[table]
                )
    seed(output=tmp_path)
    assert hashes == {
        n: hashlib.sha256((tmp_path / n).read_bytes()).hexdigest() for n in DATABASES
    }


@pytest.mark.parametrize(
    "broken", ["manager", "cycle", "reference", "total", "receipt", "contact"]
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
        "receipt": "goods_receipt_lines",
        "contact": "customers",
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
        rows[0]["quantity"] = 999
    else:
        rows[0]["email"] = "someone@real-domain.com"
    path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError):
        seed(source, output)
    assert before == {n: (output / n).read_bytes() for n in DATABASES}


def test_cli_from_another_directory_and_local_mapping_ignored(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/seed.py"),
            "--output",
            str(tmp_path / "db"),
        ],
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


def test_vietnamese_fixture_text_is_preserved():
    source = ROOT / "data/company"
    for path in [*source.glob("*.json"), source / "README.md"]:
        text = path.read_text(encoding="utf-8")
        assert "?" not in text, path.name
        assert "\ufffd" not in text, path.name
    employees = json.loads((source / "employees.json").read_text(encoding="utf-8"))
    assert employees[0]["name"] == "Nhân vật An Mộc"
