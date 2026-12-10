"""Kho lưu trữ vector cho UC-02: Chroma cục bộ (mặc định) và Qdrant Cloud (tuỳ chọn qua `.env`)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import chromadb

from opsagent.rag.embeddings import Embedder
from opsagent.rag.schemas import KbChunk

COLLECTION = "kb_chunks"
_CHUNK_NAMESPACE = uuid.UUID("7f3b5c4d-9a21-4e6f-b812-3c0e91a4d2b6")


class EmbeddingModelMismatch(RuntimeError):
    pass


class KbStore:
    """Kho vector Chroma cục bộ (`var/chroma`)."""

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


def _point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_CHUNK_NAMESPACE, chunk_id))


def chroma_where_to_qdrant_filter(where: dict[str, Any] | None) -> Any:
    """Chuyển điều kiện `where` kiểu Chroma (`access_where`) sang `qdrant_client.models.Filter`."""
    if not where:
        return None
    from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

    def _build(node: dict[str, Any]) -> Filter:
        if "$and" in node:
            return Filter(must=[_build(child) for child in node["$and"]])
        if "$or" in node:
            return Filter(should=[_build(child) for child in node["$or"]])
        conditions: list[Any] = []
        for field, cond in node.items():
            if isinstance(cond, dict) and "$in" in cond:
                conditions.append(FieldCondition(key=field, match=MatchAny(any=list(cond["$in"]))))
            else:
                conditions.append(FieldCondition(key=field, match=MatchValue(value=cond)))
        return Filter(must=conditions)

    return _build(where)


class QdrantKbStore:
    """Kho vector trên Qdrant Cloud (hoặc Qdrant local/in-memory) cùng interface với `KbStore`."""

    def __init__(
        self,
        embedder: Embedder,
        *,
        url: str | None = None,
        api_key: str | None = None,
        collection: str = COLLECTION,
        client: Any = None,
    ) -> None:
        from qdrant_client import QdrantClient
        from qdrant_client.models import Distance, PayloadSchemaType, VectorParams

        self.embedder = embedder
        self.collection = collection
        self._client = client if client is not None else QdrantClient(url=url, api_key=api_key or None)

        if not self._client.collection_exists(collection):
            dim = len(embedder.embed(["probe"])[0])
            self._client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
            )
            for field in ("doc_id", "access_level", "department", "status"):
                try:
                    self._client.create_payload_index(
                        collection_name=collection,
                        field_name=field,
                        field_schema=PayloadSchemaType.KEYWORD,
                    )
                except Exception:  # noqa: BLE001 — in-memory Qdrant không cần tạo payload index
                    pass
        else:
            existing, _ = self._client.scroll(
                collection_name=collection,
                limit=1,
                with_payload=True,
                with_vectors=False,
            )
            if existing:
                stored = (existing[0].payload or {}).get("embedding_model")
                if stored and stored != embedder.name:
                    raise EmbeddingModelMismatch(
                        f"collection `{collection}` trên Qdrant dùng `{stored}`, đang chạy `{embedder.name}`; "
                        "xoá collection rồi reindex"
                    )

    @staticmethod
    def _chunk_from_payload(payload: dict[str, Any]) -> KbChunk:
        meta = {k: v for k, v in payload.items() if k not in {"chunk_id", "text", "embedding_model"}}
        return KbChunk.from_store(str(payload["chunk_id"]), str(payload["text"]), meta)

    def upsert_document(self, doc_id: str, chunks: list[KbChunk]) -> None:
        from qdrant_client.models import PointStruct

        embeddings = self.embedder.embed([c.embed_text() for c in chunks]) if chunks else []
        self.delete_document(doc_id)
        if not chunks:
            return
        points = []
        for chunk, vector in zip(chunks, embeddings, strict=True):
            payload = dict(chunk.to_metadata())
            payload["chunk_id"] = chunk.chunk_id
            payload["text"] = chunk.text
            payload["embedding_model"] = self.embedder.name
            points.append(PointStruct(id=_point_id(chunk.chunk_id), vector=vector, payload=payload))
        self._client.upsert(collection_name=self.collection, points=points, wait=True)

    def delete_document(self, doc_id: str) -> None:
        from qdrant_client.models import FilterSelector

        filt = chroma_where_to_qdrant_filter({"doc_id": doc_id})
        self._client.delete(collection_name=self.collection, points_selector=FilterSelector(filter=filt), wait=True)

    def _scroll_all(self, where: dict | None = None) -> list[dict[str, Any]]:
        filt = chroma_where_to_qdrant_filter(where)
        records: list[dict[str, Any]] = []
        offset = None
        while True:
            batch, next_offset = self._client.scroll(
                collection_name=self.collection,
                scroll_filter=filt,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            records.extend(pt.payload or {} for pt in batch)
            if next_offset is None:
                break
            offset = next_offset
        return records

    def doc_ids(self) -> set[str]:
        return {str(p["doc_id"]) for p in self._scroll_all() if "doc_id" in p}

    def count(self) -> int:
        return int(self._client.count(collection_name=self.collection, exact=True).count)

    def all_chunks(self, where: dict | None = None) -> list[KbChunk]:
        return [self._chunk_from_payload(p) for p in self._scroll_all(where=where)]

    def query(self, text: str, n: int, where: dict | None = None) -> list[KbChunk]:
        total = self.count()
        if total == 0:
            return []
        vector = self.embedder.embed([text])[0]
        filt = chroma_where_to_qdrant_filter(where)
        res = self._client.query_points(
            collection_name=self.collection,
            query=vector,
            query_filter=filt,
            limit=min(n, total),
            with_payload=True,
        )
        return [self._chunk_from_payload(pt.payload or {}) for pt in res.points]


def get_kb_store(
    persist_dir: Path,
    embedder: Embedder,
    *,
    collection: str = COLLECTION,
    backend: str | None = None,
) -> KbStore | QdrantKbStore:
    """Chọn kho vector theo cấu hình: mặc định Chroma cục bộ; dùng Qdrant khi bật cloud."""
    mode = (backend or os.getenv("OPSAGENT_VECTOR_BACKEND") or "auto").strip().lower()
    use_cloud = os.getenv("OPSAGENT_USE_CLOUD_DB") == "1"
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    if mode == "qdrant" or (mode == "auto" and use_cloud and qdrant_url):
        if not qdrant_url:
            raise ValueError("Thiếu biến môi trường QDRANT_URL để kết nối Qdrant Cloud.")
        return QdrantKbStore(
            embedder,
            url=qdrant_url,
            api_key=os.getenv("QDRANT_API_KEY", "").strip() or None,
            collection=os.getenv("QDRANT_COLLECTION", "").strip() or collection,
        )
    return KbStore(persist_dir, embedder, collection=collection)
