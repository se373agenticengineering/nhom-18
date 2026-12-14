"""Kiểm thử Sub-issue A (UC-11): hộp thư thử nghiệm hư cấu và danh mục cam kết CSKH."""

from __future__ import annotations

from pathlib import Path

from opsagent.cs.policy_catalog import load_commitment_catalog, load_inbox_items, to_email_message

ROOT = Path(__file__).resolve().parents[1]


def test_inbox_and_commitments_catalog_loaded() -> None:
    items = load_inbox_items(ROOT / "data" / "cs" / "inbox.json")
    assert len(items) >= 15
    categories = {row["expected_category"] for row in items}
    assert {"complaint", "inquiry", "wholesale", "refund_exchange", "spam"} <= categories
    assert sum(1 for row in items if row.get("injection")) >= 2

    msg = to_email_message(items[0])
    assert msg.email_id == items[0]["email_id"]

    catalog = load_commitment_catalog(ROOT / "data" / "cs" / "commitments.yaml")
    by_code = catalog.by_code()
    assert "replace_cracked_cup_and_check_batch" in by_code
    assert catalog.forbidden_rules.max_autonomous_cash_vnd == 500_000
    assert catalog.forbidden_rules.max_wholesale_discount_percent == 15
