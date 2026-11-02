import shutil
from pathlib import Path

import pytest

from opsagent.rag.chunker import chunk_document
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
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
