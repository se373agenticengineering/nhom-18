from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from opsagent.rag.access import Requester, access_where, can_read
from opsagent.rag.bm25 import Bm25, strip_accents
from opsagent.rag.rerank import Reranker
from opsagent.rag.schemas import KbChunk, KbHit
from opsagent.rag.store import KbStore


class KbAccessViolation(PermissionError):
    """Chunk người hỏi không được đọc đã lọt qua bộ lọc trong truy vấn, tức bộ lọc quyền đang hỏng."""


RRF_K = 60
CANDIDATES = 30
RERANK_TOP = 20

HISTORY_RE = re.compile(r"\b(ban cu|truoc day|het hieu luc|lich su|quy dinh cu|nam ngoai)\b")
YEAR_RE = re.compile(r"\b(20\d\d)\b")
CLAUSE_RE = re.compile(r"\b(?:dieu|muc|khoan)\s+(\d+(?:\.\d+)*)")
SEPARATOR_RE = re.compile(r"[\s_.]+")
IDENT_TOP = 3  # câu chỉ nêu mã, không nêu điều: chỉ đẩy vài chunk BM25 cao nhất của văn bản đó


def _normalize_code(text: str) -> str:
    """ "qt fin 02", "QT_FIN_02", "qt-fin-02" đều thành "QT-FIN-02"."""
    return SEPARATOR_RE.sub("-", text.upper())


def _clause_hit(section: str, asked: str) -> bool:
    """Section của chunk khớp điều được hỏi: bằng nhau, là mục con ("2" → "2.1", "2-1"), hoặc là mục cha
    ("2.1" được hỏi, chunk chỉ cắt tới "2")."""
    base = section.split("-")[0]
    return base == asked or base.startswith(asked + ".") or asked.startswith(base + ".")


def identifier_ranking(query: str, chunks: list[KbChunk]) -> list[KbChunk]:
    """Chunk của văn bản có mã được nêu trong câu hỏi (vd "QT-FIN-02 điều 2"), để gộp thêm vào RRF.

    BM25 tách "QT-FIN-02" thành các từ ngắn, còn embedding coi mã như chuỗi vô nghĩa, nên câu hỏi
    tra theo mã hay bị chunk của văn bản khác vượt lên. Chỉ so với các mã có thật trong kho (`chunk.code`),
    không dùng regex chung, nên "covid-19" không bị coi là mã.

    Để không đẩy cả văn bản lên chiếm chỗ của tài liệu khác: câu có nêu điều/mục thì chỉ lấy chunk khớp điều đó;
    câu chỉ nêu mã thì lấy tối đa `IDENT_TOP` chunk, giữ thứ tự của `chunks` (truyền vào theo thứ tự BM25).
    """
    normalized = f"-{_normalize_code(strip_accents(query))}-"
    codes = {c.code for c in chunks if c.code and f"-{_normalize_code(c.code)}-" in normalized}
    if not codes:
        return []
    matched = [c for c in chunks if c.code in codes]
    clauses = CLAUSE_RE.findall(strip_accents(query))
    if clauses:
        return [c for c in matched if any(_clause_hit(c.section, n) for n in clauses)]
    return matched[:IDENT_TOP]


def asks_history(query: str, chunk: KbChunk) -> bool:
    """Câu hỏi có đang hỏi về quy định cũ mà chunk `superseded` này từng áp dụng không.

    Đúng khi câu hỏi dùng cụm chỉ quy định cũ ("bản cũ", "trước đây"…), hoặc nhắc
    một năm không muộn hơn năm hiệu lực của chính chunk đó. Vì vậy "năm 2025" khớp
    quy chế 2025, còn "năm 2026" thì không.
    """
    plain = strip_accents(query)
    if HISTORY_RE.search(plain):
        return True
    return any(int(y) <= chunk.effective_date.year for y in YEAR_RE.findall(plain))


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

    def get_document(self, identity: Requester, doc_id: str) -> list[KbChunk]:
        """Lấy đủ các mục của tài liệu đã biết mã, trong phạm vi quyền đọc của người hỏi."""
        scope = access_where(identity)
        document = {"doc_id": doc_id}
        where = {"$and": [scope, document]} if scope else document
        chunks = self.store.all_chunks(where=where)
        for chunk in chunks:
            if chunk.doc_id != doc_id or not can_read(identity, chunk.access_level, chunk.department):
                raise KbAccessViolation(f"chunk {chunk.chunk_id} lọt qua bộ lọc tài liệu hoặc quyền đọc")
        return sorted(chunks, key=lambda chunk: chunk.chunk_id)

    def _bm25(self, query: str, where: dict | None) -> tuple[list[KbChunk], list[KbChunk]]:
        # Dựng lại chỉ mục mỗi lần tìm (kho chỉ vài trăm chunk) để luôn theo đúng dữ liệu và quyền mới nhất sau reindex.
        # Chỉ lấy các chunk người hỏi được đọc, nên chunk bị cấm không bao giờ được chấm điểm.
        chunks = self.store.all_chunks(where=where)
        if not chunks:
            return [], []
        scored = [(s, c) for s, c in zip(Bm25([c.embed_text() for c in chunks]).scores(query), chunks, strict=True)]
        ranked = sorted(scored, key=lambda x: x[0], reverse=True)
        bm25 = [c for s, c in ranked if s > 0]
        return bm25[: self.candidates], identifier_ranking(query, [c for _, c in ranked])[: self.candidates]

    def search(self, identity: Requester, query: str, k: int = 5) -> list[KbHit]:
        where = access_where(identity)
        with ThreadPoolExecutor(max_workers=2) as pool:
            bm25_future = pool.submit(self._bm25, query, where)
            dense_future = pool.submit(self.store.query, query, self.candidates, where)
            (bm25, ident), dense = bm25_future.result(), dense_future.result()

        by_id = {c.chunk_id: c for c in bm25 + dense + ident}
        sources = {cid: [] for cid in by_id}
        for name, ranking in (("bm25", bm25), ("dense", dense), ("code", ident)):
            for c in ranking:
                sources[c.chunk_id].append(name)

        fused = rrf([[c.chunk_id for c in r] for r in (bm25, dense, ident) if r])
        candidates = [by_id[cid] for cid in sorted(fused, key=fused.get, reverse=True)][:RERANK_TOP]
        scores = self.reranker.score(query, [c.embed_text() for c in candidates])

        hits = []
        for chunk, score in zip(candidates, scores, strict=True):
            if not can_read(identity, chunk.access_level, chunk.department):
                raise KbAccessViolation(f"chunk {chunk.chunk_id} lọt qua bộ lọc quyền")
            hits.append(KbHit(chunk=chunk, score=score, sources=sources[chunk.chunk_id]))

        # Bản superseded xếp sau mọi bản active (trừ khi hỏi về quy định cũ) mà không sửa điểm,
        # nên ngưỡng từ chối vẫn so được với điểm gốc của reranker, dù thang điểm là gì.
        def rank_key(h: KbHit):
            current = h.chunk.status == "active" or asks_history(query, h.chunk)
            return (current, h.score, h.chunk.effective_date)

        hits.sort(key=rank_key, reverse=True)
        return hits[:k]
