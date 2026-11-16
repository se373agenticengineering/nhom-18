import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("validate_kb", ROOT / "scripts" / "validate_kb.py")
validate_kb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate_kb)


def test_real_kb_passes():
    assert validate_kb.validate() == []


def test_kb_catalog_matches_company_seed():
    company_dir = ROOT / "data" / "company"
    items = json.loads((company_dir / "items.json").read_text(encoding="utf-8"))
    suppliers = json.loads((company_dir / "suppliers.json").read_text(encoding="utf-8"))
    ops01 = (validate_kb.KB_DIR / "ops-01-sop-pha-che.md").read_text(encoding="utf-8")
    ops03 = (validate_kb.KB_DIR / "ops-03-ton-kho-va-dat-hang.md").read_text(encoding="utf-8")

    for item in items:
        sku = item["sku"]
        assert sku in ops01, f"{sku} missing in ops-01-sop-pha-che.md"
        assert f"| {sku} | {item['min_stock_level']} {item['unit']} |" in ops03

    for sup in suppliers:
        assert sup["tax_code"] in ops03, f"Supplier tax_code {sup['tax_code']} missing in ops-03"
        assert sup["name"] in ops03, f"Supplier {sup['name']} missing in ops-03"


@pytest.fixture
def kb_copy(tmp_path):
    dst = tmp_path / "kb"
    shutil.copytree(validate_kb.KB_DIR, dst)
    return dst


def _replace(path: Path, old: str, new: str):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_invalid_access_level(kb_copy):
    _replace(kb_copy / "hr-01-noi-quy-lao-dong.md", "access_level: internal", "access_level: secret")
    assert any("access_level không hợp lệ" in e for e in validate_kb.validate(kb_copy))


def test_doc_id_must_match_filename(kb_copy):
    _replace(kb_copy / "hr-01-noi-quy-lao-dong.md", "doc_id: hr-01-noi-quy-lao-dong", "doc_id: khac")
    assert any("khác tên file" in e for e in validate_kb.validate(kb_copy))


def test_broken_supersede_link(kb_copy):
    _replace(kb_copy / "hr-03-quy-che-nghi-phep-2026.md", "supersedes: hr-02-quy-che-nghi-phep-2025\n", "")
    assert any("thiếu `supersedes" in e for e in validate_kb.validate(kb_copy))


def test_section_outside_its_article(kb_copy):
    _replace(kb_copy / "hr-01-noi-quy-lao-dong.md", "### 2.1 Khối văn phòng", "### 3.1 Khối văn phòng")
    assert any("nằm trong Điều 2" in e for e in validate_kb.validate(kb_copy))


def test_minimum_document_count(kb_copy):
    for path in sorted(kb_copy.glob("mkt-*.md")) + sorted(kb_copy.glob("gen-*.md")):
        path.unlink()
    assert any("cần ≥ 25" in e for e in validate_kb.validate(kb_copy))


def test_unknown_owner_employee_rejected(kb_copy):
    _replace(kb_copy / "hr-01-noi-quy-lao-dong.md", "owner: emp_002", "owner: emp_999")
    assert any("không tồn tại trong data/company/employees.json" in e for e in validate_kb.validate(kb_copy))


def test_retired_v1_catalog_key_rejected(kb_copy):
    _replace(kb_copy / "ops-01-sop-pha-che.md", "milk_dongxanh_1l", "milk_fresh")
    assert any("chứa mã schema v1 đã loại bỏ" in e for e in validate_kb.validate(kb_copy))
