import shutil
from pathlib import Path

import pytest

from opsagent.rag.chunker import chunk_document
from opsagent.rag.embeddings import HashEmbedder, get_embedder
from opsagent.rag.ingest import KbInvalid, ingest
from opsagent.rag.loader import load_kb
from opsagent.rag.store import EmbeddingModelMismatch, KbStore

KB_DIR = Path(__file__).resolve().parents[2] / "data" / "kb"


@pytest.fixture
def kb_dir(tmp_path):
    dst = tmp_path / "kb"
    shutil.copytree(KB_DIR, dst)
    return dst


@pytest.fixture
def store(tmp_path):
    return KbStore(tmp_path / "chroma", HashEmbedder())


def expected_chunks(kb_dir):
    return [c for d in load_kb(kb_dir) for c in chunk_document(d)]


def test_reindex_twice_no_duplicates(kb_dir, store):
    first = ingest(kb_dir, store)
    second = ingest(kb_dir, store)
    assert first == second
    assert store.count() == first["chunks"] == len(expected_chunks(kb_dir))


def test_metadata_roundtrip(kb_dir, store):
    ingest(kb_dir, store)
    stored = {c.chunk_id: c for c in store.all_chunks()}
    for chunk in expected_chunks(kb_dir):
        assert stored[chunk.chunk_id] == chunk


def test_edited_document_replaces_old_chunks(kb_dir, store):
    ingest(kb_dir, store)
    path = kb_dir / "hr-07-phuc-loi-nhan-vien.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(text[: text.index("## Điều 3.")], encoding="utf-8")
    ingest(kb_dir, store)
    ids = {c.chunk_id for c in store.all_chunks() if c.doc_id == "hr-07-phuc-loi-nhan-vien"}
    assert "hr-07-phuc-loi-nhan-vien#3.1" not in ids
    assert "hr-07-phuc-loi-nhan-vien#1.1" in ids


def test_deleted_document_removed(kb_dir, store):
    ingest(kb_dir, store)
    (kb_dir / "mkt-01-nhan-dien-thuong-hieu.md").unlink()
    result = ingest(kb_dir, store)
    assert result["removed"] == 1
    assert "mkt-01-nhan-dien-thuong-hieu" not in store.doc_ids()


def test_embedding_model_mismatch(tmp_path):
    KbStore(tmp_path / "chroma", HashEmbedder(256))
    with pytest.raises(EmbeddingModelMismatch):
        KbStore(tmp_path / "chroma", HashEmbedder(128))


def test_empty_or_missing_dir_keeps_index(kb_dir, store, tmp_path):
    ingest(kb_dir, store)
    before = store.count()
    empty = tmp_path / "empty"
    empty.mkdir()
    for bad in (empty, tmp_path / "khong-co"):
        with pytest.raises(KbInvalid):
            ingest(bad, store)
    assert store.count() == before


def test_invalid_kb_keeps_index(kb_dir, store):
    ingest(kb_dir, store)
    before = store.count()
    path = kb_dir / "hr-01-noi-quy-lao-dong.md"
    path.write_text(path.read_text(encoding="utf-8").replace("access_level: internal", "access_level: secret"), "utf-8")
    with pytest.raises(KbInvalid, match="access_level"):
        ingest(kb_dir, store)
    assert store.count() == before


def test_duplicate_section_rejected(kb_dir, store):
    path = kb_dir / "hr-07-phuc-loi-nhan-vien.md"
    path.write_text(path.read_text(encoding="utf-8").replace("### 1.2 Giảm giá", "### 1.1 Giảm giá"), "utf-8")
    with pytest.raises(KbInvalid, match="chunk_id trùng"):
        ingest(kb_dir, store)


class BrokenEmbedder(HashEmbedder):
    def embed(self, texts):
        raise RuntimeError("hết bộ nhớ")


def test_embed_failure_keeps_old_chunks(kb_dir, tmp_path):
    ingest(kb_dir, KbStore(tmp_path / "chroma", HashEmbedder()))
    broken = KbStore(tmp_path / "chroma", BrokenEmbedder())
    before = broken.count()
    with pytest.raises(RuntimeError):
        ingest(kb_dir, broken)
    assert broken.count() == before


def test_heading_with_separator_roundtrip(kb_dir, store):
    path = kb_dir / "hr-07-phuc-loi-nhan-vien.md"
    path.write_text(path.read_text(encoding="utf-8").replace("### 3.2 Gửi xe", "### 3.2 Gửi xe > bãi riêng"), "utf-8")
    ingest(kb_dir, store)
    chunk = next(c for c in store.all_chunks() if c.chunk_id == "hr-07-phuc-loi-nhan-vien#3.2")
    assert chunk.heading_path[-1] == "3.2 Gửi xe > bãi riêng"


def test_bad_embedder_name():
    with pytest.raises(ValueError, match="hash-<số chiều>"):
        get_embedder("hash-abc")
