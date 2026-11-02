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
from opsagent.rag.loader import load_kb
from opsagent.rag.store import KbStore

log = logging.getLogger("opsagent.rag.ingest")

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_KB_DIR = ROOT / "data" / "kb"
DEFAULT_STORE_DIR = Path(os.getenv("DB_DIR", ROOT / "var")) / "chroma"


def ingest(kb_dir: Path, store: KbStore) -> dict[str, int]:
    docs = load_kb(kb_dir)
    total = 0
    for doc in docs:
        chunks = chunk_document(doc)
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
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ingest(args.kb_dir, KbStore(args.store, get_embedder(args.embedder)))


if __name__ == "__main__":
    main()
