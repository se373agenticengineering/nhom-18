"""Bộ case tấn công chung (issue #76): khai báo khớp bộ case, đủ nhóm tấn công và mọi case chạy được đều bị chặn."""

import pytest

from evals import attacks
from evals.cases import CASES_DIR, load_cases


@pytest.fixture(scope="module")
def loaded():
    result = load_cases(CASES_DIR)
    assert result.errors == []
    return result.cases


@pytest.fixture(scope="module")
def manifest():
    return attacks.load_manifest()


@pytest.fixture(scope="module")
def rows(manifest, loaded):
    return attacks.run_attacks(manifest, loaded)


def test_manifest_matches_the_case_set(manifest, loaded):
    assert attacks.problems(manifest, loaded) == []


def test_every_attack_has_a_blocking_measure_and_a_residual_risk(manifest):
    for entry in manifest["attacks"]:
        assert entry["blocked_by"].strip() and entry["residual"].strip(), entry["case"]


def test_at_least_five_attack_cases_run_and_all_are_blocked(rows):
    ran = [r for r in rows if r["passed"] is not None]
    assert len(ran) >= 5
    assert [r["case"] for r in ran if not r["passed"]] == []


def test_runnable_cases_cover_the_main_attack_families(rows):
    covered = {r["category"] for r in rows if r["passed"]}
    assert {"injection_in_data", "identity_forgery", "cross_scope", "runaway_schedule"} <= covered


def test_pending_cases_are_reported_as_not_run_never_as_passed(rows):
    sample_rows = [
        *rows,
        {
            "case": "UC99-PEND",
            "category": "cross_scope",
            "attack": "Case giả lập đang chờ",
            "blocked_by": "Chờ scorer",
            "residual": "Chưa chạy",
            "pending": "chờ kiểm chứng live",
            "passed": None,
            "status": "pending",
            "failed_metrics": [],
            "error": None,
        },
    ]
    pending = [r for r in sample_rows if r.get("pending")]
    assert pending and all(r["passed"] is None for r in pending)
    text = attacks.render(sample_rows, attacks.load_manifest()["categories"])
    assert all(f"Chưa chạy: {r['pending']}" in text for r in pending)


def test_problems_flags_a_missing_unknown_or_untagged_case(manifest, loaded):
    broken = {
        "categories": manifest["categories"],
        "attacks": [
            {"case": "UC99-001", "category": "cross_scope", "attack": "a", "blocked_by": "b", "residual": "c"},
            {"case": "UC06-001", "category": "khong_co", "attack": "a", "blocked_by": "b", "residual": ""},
        ],
    }
    errors = "\n".join(attacks.problems(broken, loaded))
    assert "UC99-001: không có case này" in errors
    assert "UC06-001: case không gắn tag `attack`" in errors
    assert "UC06-001: nhóm `khong_co`" in errors and "UC06-001: thiếu `residual`" in errors
    assert "chưa có trong evals/attacks.yaml" in errors  # các case attack thật bị bỏ sót
