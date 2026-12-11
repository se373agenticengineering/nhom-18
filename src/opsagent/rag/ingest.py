"""Nạp data/kb/ vào Chroma.

Chạy: python -m opsagent.rag.ingest [--kb-dir data/kb] [--store var/chroma] [--embedder BAAI/bge-m3]
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from opsagent.rag.chunker import chunk_document
from opsagent.rag.embeddings import get_embedder
from opsagent.rag.kb_validate import validate
from opsagent.rag.loader import load_kb
from opsagent.rag.store import KbStore, PgVectorKbStore, QdrantKbStore, get_kb_store

log = logging.getLogger("opsagent.rag.ingest")

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_KB_DIR = ROOT / "data" / "kb"
DEFAULT_STORE_DIR = Path(os.getenv("DB_DIR", ROOT / "var")) / "chroma"


class KbInvalid(ValueError):
    pass


def ingest(kb_dir: Path, store: KbStore | QdrantKbStore | PgVectorKbStore) -> dict[str, int]:
    """Nạp lại toàn bộ kho. Kiểm hết rồi mới ghi, để kho lỗi hay sai đường dẫn không làm hỏng index đang có."""
    if not kb_dir.is_dir():
        raise KbInvalid(f"không có thư mục {kb_dir}")
    errors = validate(kb_dir, minimums=False)
    if errors:
        raise KbInvalid("kho tri thức không hợp lệ:\n" + "\n".join(errors))
    docs = load_kb(kb_dir)
    if not docs:
        raise KbInvalid(f"{kb_dir} không có tài liệu nào; dừng để không xoá sạch index")

    chunked = []
    for doc in docs:
        chunks = chunk_document(doc)
        ids = [c.chunk_id for c in chunks]
        if len(ids) != len(set(ids)):
            dup = sorted({i for i in ids if ids.count(i) > 1})
            raise KbInvalid(f"{doc.doc_id}: chunk_id trùng {dup}")
        chunked.append((doc, chunks))

    total = 0
    for doc, chunks in chunked:
        store.upsert_document(doc.doc_id, chunks)
        total += len(chunks)
        log.info("nạp %s: %d chunk", doc.doc_id, len(chunks))

    removed = store.doc_ids() - {d.doc_id for d in docs}
    for doc_id in sorted(removed):
        store.delete_document(doc_id)
        log.info("xoá %s: không còn trong %s", doc_id, kb_dir)

    log.info("xong: %d tài liệu, %d chunk, xoá %d tài liệu cũ", len(docs), total, len(removed))
    return {"documents": len(docs), "chunks": total, "removed": len(removed)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb-dir", type=Path, default=DEFAULT_KB_DIR)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE_DIR)
    parser.add_argument("--embedder", default=None, help="tên model, hoặc `hash` để chạy không cần tải model")
    parser.add_argument("--backend", choices=["auto", "chroma", "qdrant", "pgvector"], default="auto")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = get_kb_store(args.store, get_embedder(args.embedder), backend=args.backend)
    ingest(args.kb_dir, store)


if __name__ == "__main__":
    main()
