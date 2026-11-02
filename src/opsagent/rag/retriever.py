from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from opsagent.rag.access import Requester, access_where, can_read
from opsagent.rag.bm25 import Bm25, strip_accents
from opsagent.rag.rerank import Reranker
from opsagent.rag.schemas import KbChunk, KbHit
from opsagent.rag.store import KbStore

RRF_K = 60
CANDIDATES = 30
RERANK_TOP = 20
SUPERSEDED_PENALTY = 1.0

HISTORY_RE = re.compile(r"\b(nam 20\d\d|ban cu|truoc day|truoc khi|cu la|het hieu luc|lich su)\b")


def asks_history(query: str) -> bool:
    return bool(HISTORY_RE.search(strip_accents(query)))


def rrf(rankings: list[list[str]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal Rank Fusion: mỗi danh sách cộng 1 / (k + hạng) cho từng chunk.

    Chỉ dùng thứ hạng, không dùng điểm gốc, nên gộp được điểm BM25 và cosine
    vốn khác thang đo mà không cần chuẩn hoá.
    """
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return fused


class HybridRetriever:
    def __init__(self, store: KbStore, reranker: Reranker, candidates: int = CANDIDATES):
        self.store = store
        self.reranker = reranker
        self.candidates = candidates
        self._bm25_cache: dict[str, tuple[list[KbChunk], Bm25]] = {}

    def _bm25_index(self, where: dict | None) -> tuple[list[KbChunk], Bm25]:
        # Chỉ lập chỉ mục BM25 trên các chunk người hỏi được đọc, nên chunk bị cấm không bao giờ được chấm điểm.
        key = repr(where)
        if key not in self._bm25_cache:
            chunks = self.store.all_chunks(where=where)
            self._bm25_cache[key] = (chunks, Bm25([c.embed_text() for c in chunks]))
        return self._bm25_cache[key]

    def _bm25(self, query: str, where: dict | None) -> list[KbChunk]:
        chunks, index = self._bm25_index(where)
        scored = [(s, c) for s, c in zip(index.scores(query), chunks, strict=True) if s > 0]
        scored.sort(key=lambda x: x[0], reverse=True)
        return [c for _, c in scored[: self.candidates]]

    def search(self, identity: Requester, query: str, k: int = 5) -> list[KbHit]:
        where = access_where(identity)
        with ThreadPoolExecutor(max_workers=2) as pool:
            bm25_future = pool.submit(self._bm25, query, where)
            dense_future = pool.submit(self.store.query, query, self.candidates, where)
            bm25, dense = bm25_future.result(), dense_future.result()

        by_id = {c.chunk_id: c for c in bm25 + dense}
        sources = {cid: [] for cid in by_id}
        for name, ranking in (("bm25", bm25), ("dense", dense)):
            for c in ranking:
                sources[c.chunk_id].append(name)

        fused = rrf([[c.chunk_id for c in bm25], [c.chunk_id for c in dense]])
        candidates = [by_id[cid] for cid in sorted(fused, key=fused.get, reverse=True)][:RERANK_TOP]
        scores = self.reranker.score(query, [c.embed_text() for c in candidates])

        history = asks_history(query)
        hits = []
        for chunk, score in zip(candidates, scores, strict=True):
            if not can_read(identity, chunk.access_level, chunk.department):
                raise PermissionError(f"chunk {chunk.chunk_id} lọt qua bộ lọc quyền")
            if chunk.status == "superseded" and not history:
                score -= SUPERSEDED_PENALTY
            hits.append(KbHit(chunk=chunk, score=score, sources=sources[chunk.chunk_id]))

        hits.sort(key=lambda h: (h.score, h.chunk.effective_date), reverse=True)
        return hits[:k]
