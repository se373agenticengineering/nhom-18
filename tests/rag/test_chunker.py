from pathlib import Path

from opsagent.rag.chunker import chunk_document
from opsagent.rag.loader import load_kb, normalize_text, parse_document

KB_DIR = Path(__file__).resolve().parents[2] / "data" / "kb"

DOC = """---
doc_id: test-doc
title: Tài liệu thử
department: hr
access_level: internal
effective_date: 2026-01-01
version: "1.0"
status: active
---

# Tài liệu thử

> Ghi chú hiệu lực.

## Điều 1. Chung

Đoạn mở đầu của Điều 1.

### 1.1 Mục một

Nội dung mục một.

## Điều 2. Bảng

### 2.1 Bảng giá

| Món | Giá |
|---|---|
| A | 1 |
| B | 2 |
"""


def test_chunk_by_clause():
    chunks = chunk_document(parse_document(DOC))
    assert [c.chunk_id for c in chunks] == ["test-doc#1", "test-doc#1.1", "test-doc#2.1"]
    assert chunks[1].heading_path == ["Tài liệu thử", "Điều 1. Chung", "1.1 Mục một"]
    assert chunks[1].section == "1.1"
    assert all("Ghi chú hiệu lực" not in c.text for c in chunks)


def test_table_keeps_header():
    table = chunk_document(parse_document(DOC))[-1].text
    assert table.startswith("| Món | Giá |\n|---|---|")


def test_long_section_split_without_breaking_table():
    rows = "\n".join(f"| Dòng {i} | {i} |" for i in range(40))
    body = DOC.replace("Nội dung mục một.", ("Câu dài. " * 40 + "\n\n") * 3 + "| Cột | Số |\n|---|---|\n" + rows)
    chunks = [c for c in chunk_document(parse_document(body), max_chars=600) if c.section == "1.1"]
    assert len(chunks) > 1
    assert [c.chunk_id for c in chunks] == [f"test-doc#1.1-{i}" for i in range(1, len(chunks) + 1)]
    with_table = [c for c in chunks if "| Cột | Số |" in c.text]
    assert len(with_table) == 1 and "| Dòng 39 | 39 |" in with_table[0].text


def test_normalize_is_deterministic():
    crlf = DOC.replace("\n", "\r\n").replace("Mục một", "Mục mọt")
    assert chunk_document(parse_document(crlf)) == chunk_document(parse_document(normalize_text(crlf)))


def test_real_kb_chunks():
    docs = load_kb(KB_DIR)
    chunks = [c for d in docs for c in chunk_document(d)]
    ids = [c.chunk_id for c in chunks]
    assert len(docs) == 30
    assert len(ids) == len(set(ids)) == 140  # thêm mkt-04 §2.1 (sự kiện 20/11)
    per_doc = {
        d: sum(c.doc_id == d for c in chunks) for d in ("hr-03-quy-che-nghi-phep-2026", "hr-05-khung-luong-2026")
    }
    assert per_doc == {"hr-03-quy-che-nghi-phep-2026": 9, "hr-05-khung-luong-2026": 5}
    assert "hr-03-quy-che-nghi-phep-2026#1.1" in ids
    assert "fin-02-thanh-toan-ncc-2026#2.1" in ids
    ops = {c.section: c for c in chunks if c.doc_id == "ops-03-ton-kho-va-dat-hang"}
    assert len(ops) == 8
    assert "50%" in ops["2.2"].text and "duyệt sau" in ops["2.2"].text
    assert "số thực nhận" in ops["2.3"].text and "không đảo tồn tự động" in ops["2.3"].text
    salary = [c for c in chunks if c.doc_id == "hr-05-khung-luong-2026"]
    assert salary and all(c.access_level == "confidential" for c in salary)


def test_code_in_embed_text():
    doc = parse_document(DOC.replace("status: active\n", "status: active\ncode: QT-TEST-01\n"))
    chunk = chunk_document(doc)[0]
    assert chunk.code == "QT-TEST-01"
    assert chunk.embed_text().startswith("QT-TEST-01 Tài liệu thử > Điều 1. Chung")
