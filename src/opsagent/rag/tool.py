"""Tool `kb_search` cho agent (contracts §6)."""

from __future__ import annotations

import logging
from functools import lru_cache

from opsagent.rag.access import Requester
from opsagent.rag.embeddings import get_embedder
from opsagent.rag.ingest import DEFAULT_STORE_DIR
from opsagent.rag.rerank import get_reranker
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

log = logging.getLogger("opsagent.rag.tool")

MAX_K = 10

KB_SEARCH_SCHEMA = {
    "name": "kb_search",
    "description": (
        "Tìm trong kho quy định, SOP nội bộ của Gỗ Mộc. Trả về các đoạn liên quan kèm mã trích dẫn "
        "[doc_id §mục]. Chỉ trả tài liệu người hỏi được phép đọc."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Câu hỏi hoặc từ khoá, tiếng Việt có hoặc không dấu"},
            "k": {"type": "integer", "minimum": 1, "maximum": MAX_K, "default": 5},
        },
        "required": ["query"],
    },
}


@lru_cache(maxsize=1)
def default_retriever() -> HybridRetriever:
    return HybridRetriever(KbStore(DEFAULT_STORE_DIR, get_embedder()), get_reranker())


def kb_search(identity: Requester, query: str, k: int = 5, retriever: HybridRetriever | None = None) -> dict:
    query = (query or "").strip()
    if not query:
        return {"status": "failed", "error": {"code": "validation_failed", "message": "query rỗng", "retryable": False}}
    k = max(1, min(int(k), MAX_K))
    try:
        hits = (retriever or default_retriever()).search(identity, query, k)
    except Exception as exc:
        log.exception("kb_search lỗi")
        return {"status": "failed", "error": {"code": "tool_error", "message": str(exc), "retryable": False}}
    return {
        "status": "done",
        "hits": [
            {
                "citation": h.chunk.citation(),
                "chunk_id": h.chunk.chunk_id,
                "heading_path": h.chunk.heading_path,
                "text": h.chunk.text,
                "version": h.chunk.version,
                "status": h.chunk.status,
                "effective_date": h.chunk.effective_date.isoformat(),
                "score": round(h.score, 4),
                "sources": h.sources,
            }
            for h in hits
        ],
    }
