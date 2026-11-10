import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("validate_kb", ROOT / "scripts" / "validate_kb.py")
validate_kb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validate_kb)


def test_real_kb_passes():
    assert validate_kb.validate() == []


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
