from __future__ import annotations

from pathlib import Path

import chromadb

from opsagent.rag.embeddings import Embedder
from opsagent.rag.schemas import KbChunk

COLLECTION = "kb_chunks"


class EmbeddingModelMismatch(RuntimeError):
    pass


class KbStore:
    def __init__(self, persist_dir: Path, embedder: Embedder, collection: str = COLLECTION):
        self.embedder = embedder
        self._client = chromadb.PersistentClient(path=str(persist_dir))
        self._col = self._client.get_or_create_collection(
            collection,
            metadata={"embedding_model": embedder.name, "hnsw:space": "cosine"},
        )
        stored = (self._col.metadata or {}).get("embedding_model")
        if stored != embedder.name:
            raise EmbeddingModelMismatch(
                f"collection `{collection}` dùng `{stored}`, đang chạy `{embedder.name}`; xoá thư mục store rồi reindex"
            )

    def upsert_document(self, doc_id: str, chunks: list[KbChunk]) -> None:
        # Tính embedding trước khi xoá, để embedder lỗi thì bản cũ trong index vẫn còn nguyên.
        embeddings = self.embedder.embed([c.embed_text() for c in chunks]) if chunks else []
        self.delete_document(doc_id)
        if not chunks:
            return
        self._col.add(
            ids=[c.chunk_id for c in chunks],
            documents=[c.text for c in chunks],
            metadatas=[c.to_metadata() for c in chunks],
            embeddings=embeddings,
        )

    def delete_document(self, doc_id: str) -> None:
        self._col.delete(where={"doc_id": doc_id})

    def doc_ids(self) -> set[str]:
        return {m["doc_id"] for m in self._col.get(include=["metadatas"])["metadatas"]}

    def count(self) -> int:
        return self._col.count()

    def all_chunks(self, where: dict | None = None) -> list[KbChunk]:
        res = self._col.get(where=where, include=["documents", "metadatas"])
        return [
            KbChunk.from_store(i, d, m) for i, d, m in zip(res["ids"], res["documents"], res["metadatas"], strict=True)
        ]

    def query(self, text: str, n: int, where: dict | None = None) -> list[KbChunk]:
        total = self.count()
        if total == 0:
            return []
        res = self._col.query(
            query_embeddings=self.embedder.embed([text]),
            n_results=min(n, total),
            where=where,
            include=["documents", "metadatas"],
        )
        return [
            KbChunk.from_store(i, d, m)
            for i, d, m in zip(res["ids"][0], res["documents"][0], res["metadatas"][0], strict=True)
        ]
