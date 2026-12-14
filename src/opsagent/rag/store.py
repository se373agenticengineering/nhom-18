"""Kho lưu trữ vector cho UC-02: Chroma cục bộ (mặc định), Neon pgvector hoặc Qdrant Cloud."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any

import chromadb

from opsagent.rag.embeddings import Embedder
from opsagent.rag.schemas import KbChunk

COLLECTION = "kb_chunks"
_CHUNK_NAMESPACE = uuid.UUID("7f3b5c4d-9a21-4e6f-b812-3c0e91a4d2b6")
_ALLOWED_WHERE_FIELDS = frozenset(
    {"doc_id", "code", "heading_path", "department", "access_level", "effective_date", "version", "status"}
)
_COLLECTION_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,47}$")


class EmbeddingModelMismatch(RuntimeError):
    pass


class KbStore:
    """Kho vector Chroma cục bộ, chạy trong bộ nhớ khi không có thư mục lưu."""

    def __init__(self, persist_dir: Path | None, embedder: Embedder, collection: str = COLLECTION):
        self.embedder = embedder
        self._client = (
            chromadb.EphemeralClient() if persist_dir is None else chromadb.PersistentClient(path=str(persist_dir))
        )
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


def chroma_where_to_sql(where: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """Chuyển điều kiện `where` kiểu Chroma (`access_where`) sang mệnh đề SQL an toàn với tham số hoá."""
    if not where:
        return "1 = 1", {}

    params: dict[str, Any] = {}
    counter = 0

    def _next_param(value: Any) -> str:
        nonlocal counter
        key = f"p_{counter}"
        counter += 1
        params[key] = value
        return f":{key}"

    def _build(node: dict[str, Any]) -> str:
        if "$and" in node:
            parts = [_build(child) for child in node["$and"]]
            return "(" + " AND ".join(parts) + ")" if parts else "1 = 1"
        if "$or" in node:
            parts = [_build(child) for child in node["$or"]]
            return "(" + " OR ".join(parts) + ")" if parts else "1 = 0"
        clauses: list[str] = []
        for field, cond in node.items():
            if field not in _ALLOWED_WHERE_FIELDS:
                raise ValueError(f"Trường lọc KB không được phép: {field!r}")
            if isinstance(cond, dict) and "$in" in cond:
                vals = list(cond["$in"])
                if not vals:
                    clauses.append("1 = 0")
                else:
                    placeholders = ", ".join(_next_param(v) for v in vals)
                    clauses.append(f"{field} IN ({placeholders})")
            else:
                clauses.append(f"{field} = {_next_param(cond)}")
        if not clauses:
            return "1 = 1"
        return "(" + " AND ".join(clauses) + ")" if len(clauses) > 1 else clauses[0]

    return _build(where), params


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(str(float(x)) for x in vec) + "]"


class PgVectorKbStore:
    """Kho vector trên PostgreSQL + pgvector (Neon Free), cùng interface với `KbStore`."""

    def __init__(
        self,
        embedder: Embedder,
        *,
        dsn: str | None = None,
        collection: str = COLLECTION,
        engine: Any = None,
    ) -> None:
        if not _COLLECTION_RE.fullmatch(collection):
            raise ValueError(f"Tên collection không hợp lệ: {collection!r}")
        self.embedder = embedder
        self.collection = collection
        self._table = f"pgvec_{collection}"

        if engine is not None:
            self._engine = engine
        else:
            from sqlalchemy import create_engine

            raw_url = (dsn or os.getenv("NEON_DATABASE_URL", "")).strip()
            if not raw_url:
                raise ValueError("Thiếu biến môi trường NEON_DATABASE_URL để kết nối pgvector.")
            if raw_url.startswith("postgresql://") and "+psycopg" not in raw_url:
                raw_url = "postgresql+psycopg://" + raw_url[len("postgresql://") :]
            self._engine = create_engine(
                raw_url,
                pool_pre_ping=True,
                pool_size=4,
                max_overflow=4,
                connect_args={"prepare_threshold": 0},
                future=True,
            )

        self._ensure_schema()

    def _ensure_schema(self) -> None:
        from sqlalchemy import text

        with self._engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS kb_collections ("
                    "collection TEXT PRIMARY KEY, "
                    "embedding_model TEXT NOT NULL, "
                    "dim INTEGER NOT NULL)"
                )
            )
            row = conn.execute(
                text("SELECT embedding_model, dim FROM kb_collections WHERE collection = :c"),
                {"c": self.collection},
            ).fetchone()
            if row is not None:
                stored_model, dim = str(row[0]), int(row[1])
                if stored_model != self.embedder.name:
                    raise EmbeddingModelMismatch(
                        f"collection `{self.collection}` trên pgvector dùng `{stored_model}`, "
                        f"đang chạy `{self.embedder.name}`; xoá collection rồi reindex"
                    )
            else:
                dim = int(getattr(self.embedder, "dim", 0) or len(self.embedder.embed(["probe"])[0]))
                conn.execute(
                    text(
                        "INSERT INTO kb_collections (collection, embedding_model, dim) "
                        "VALUES (:c, :m, :d) ON CONFLICT (collection) DO NOTHING"
                    ),
                    {"c": self.collection, "m": self.embedder.name, "d": dim},
                )
                recheck = conn.execute(
                    text("SELECT embedding_model FROM kb_collections WHERE collection = :c"),
                    {"c": self.collection},
                ).scalar()
                if recheck and str(recheck) != self.embedder.name:
                    raise EmbeddingModelMismatch(
                        f"collection `{self.collection}` trên pgvector dùng `{recheck}`, "
                        f"đang chạy `{self.embedder.name}`; xoá collection rồi reindex"
                    )

            conn.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {self._table} ("
                    "chunk_id TEXT PRIMARY KEY, "
                    "doc_id TEXT NOT NULL, "
                    "code TEXT NOT NULL, "
                    "heading_path TEXT NOT NULL, "
                    "department TEXT NOT NULL, "
                    "access_level TEXT NOT NULL, "
                    "effective_date TEXT NOT NULL, "
                    "version TEXT NOT NULL, "
                    "status TEXT NOT NULL, "
                    "text TEXT NOT NULL, "
                    f"embedding vector({dim}) NOT NULL)"
                )
            )
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS idx_{self._table}_doc ON {self._table} (doc_id)"))
            conn.execute(
                text(f"CREATE INDEX IF NOT EXISTS idx_{self._table}_access ON {self._table} (access_level, department)")
            )
            if dim <= 2000:
                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS idx_{self._table}_vec "
                        f"ON {self._table} USING hnsw (embedding vector_cosine_ops)"
                    )
                )

    @staticmethod
    def _chunk_from_row(row: Any) -> KbChunk:
        meta = {
            "doc_id": row["doc_id"],
            "code": row["code"],
            "heading_path": row["heading_path"],
            "department": row["department"],
            "access_level": row["access_level"],
            "effective_date": row["effective_date"],
            "version": row["version"],
            "status": row["status"],
        }
        return KbChunk.from_store(str(row["chunk_id"]), str(row["text"]), meta)

    def upsert_document(self, doc_id: str, chunks: list[KbChunk]) -> None:
        from sqlalchemy import text

        embeddings = self.embedder.embed([c.embed_text() for c in chunks]) if chunks else []
        rows = []
        for chunk, vector in zip(chunks, embeddings, strict=True):
            meta = chunk.to_metadata()
            rows.append(
                {
                    "chunk_id": chunk.chunk_id,
                    "doc_id": meta["doc_id"],
                    "code": meta["code"],
                    "heading_path": meta["heading_path"],
                    "department": meta["department"],
                    "access_level": meta["access_level"],
                    "effective_date": meta["effective_date"],
                    "version": meta["version"],
                    "status": meta["status"],
                    "text": chunk.text,
                    "embedding": _vector_literal(vector),
                }
            )
        with self._engine.begin() as conn:
            conn.execute(text(f"DELETE FROM {self._table} WHERE doc_id = :doc_id"), {"doc_id": doc_id})
            if rows:
                conn.execute(
                    text(
                        f"INSERT INTO {self._table} "
                        "(chunk_id, doc_id, code, heading_path, department, access_level, "
                        "effective_date, version, status, text, embedding) "
                        "VALUES (:chunk_id, :doc_id, :code, :heading_path, :department, :access_level, "
                        ":effective_date, :version, :status, :text, CAST(:embedding AS vector)) "
                        "ON CONFLICT (chunk_id) DO UPDATE SET "
                        "doc_id = EXCLUDED.doc_id, code = EXCLUDED.code, heading_path = EXCLUDED.heading_path, "
                        "department = EXCLUDED.department, access_level = EXCLUDED.access_level, "
                        "effective_date = EXCLUDED.effective_date, version = EXCLUDED.version, "
                        "status = EXCLUDED.status, text = EXCLUDED.text, embedding = EXCLUDED.embedding"
                    ),
                    rows,
                )

    def delete_document(self, doc_id: str) -> None:
        from sqlalchemy import text

        with self._engine.begin() as conn:
            conn.execute(text(f"DELETE FROM {self._table} WHERE doc_id = :doc_id"), {"doc_id": doc_id})

    def doc_ids(self) -> set[str]:
        from sqlalchemy import text

        with self._engine.connect() as conn:
            rows = conn.execute(text(f"SELECT DISTINCT doc_id FROM {self._table}")).fetchall()
        return {str(r[0]) for r in rows}

    def count(self) -> int:
        from sqlalchemy import text

        with self._engine.connect() as conn:
            return int(conn.execute(text(f"SELECT COUNT(*) FROM {self._table}")).scalar() or 0)

    def all_chunks(self, where: dict | None = None) -> list[KbChunk]:
        from sqlalchemy import text

        clause, params = chroma_where_to_sql(where)
        sql = text(
            f"SELECT chunk_id, doc_id, code, heading_path, department, access_level, "
            f"effective_date, version, status, text FROM {self._table} WHERE {clause}"
        )
        with self._engine.connect() as conn:
            rows = conn.execute(sql, params).mappings().all()
        return [self._chunk_from_row(r) for r in rows]

    def query(self, text_query: str, n: int, where: dict | None = None) -> list[KbChunk]:
        if n <= 0 or self.count() == 0:
            return []
        from sqlalchemy import text

        vector = self.embedder.embed([text_query])[0]
        clause, params = chroma_where_to_sql(where)
        params["qvec"] = _vector_literal(vector)
        params["limit"] = int(n)
        sql = text(
            f"SELECT chunk_id, doc_id, code, heading_path, department, access_level, "
            f"effective_date, version, status, text FROM {self._table} "
            f"WHERE {clause} ORDER BY embedding <=> CAST(:qvec AS vector) ASC LIMIT :limit"
        )
        with self._engine.connect() as conn:
            rows = conn.execute(sql, params).mappings().all()
        return [self._chunk_from_row(r) for r in rows]


def get_kb_store(
    persist_dir: Path,
    embedder: Embedder,
    *,
    collection: str = COLLECTION,
    backend: str | None = None,
) -> KbStore | QdrantKbStore | PgVectorKbStore:
    """Chọn kho vector theo cấu hình: mặc định Chroma cục bộ; dùng Qdrant hoặc Neon pgvector khi bật cloud."""
    mode = (backend or os.getenv("OPSAGENT_VECTOR_BACKEND") or "auto").strip().lower()
    use_cloud = os.getenv("OPSAGENT_USE_CLOUD_DB") == "1"
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    neon_url = os.getenv("NEON_DATABASE_URL", "").strip()
    resolved_collection = (
        os.getenv("PGVECTOR_COLLECTION", "").strip() or os.getenv("QDRANT_COLLECTION", "").strip() or collection
    )

    if mode == "qdrant" or (mode == "auto" and use_cloud and qdrant_url):
        if not qdrant_url:
            raise ValueError("Thiếu biến môi trường QDRANT_URL để kết nối Qdrant Cloud.")
        return QdrantKbStore(
            embedder,
            url=qdrant_url,
            api_key=os.getenv("QDRANT_API_KEY", "").strip() or None,
            collection=resolved_collection,
        )
    if mode in {"pgvector", "neon"} or (mode == "auto" and use_cloud and neon_url):
        if not neon_url:
            raise ValueError("Thiếu biến môi trường NEON_DATABASE_URL để kết nối Neon pgvector.")
        return PgVectorKbStore(
            embedder,
            dsn=neon_url,
            collection=resolved_collection,
        )
    return KbStore(persist_dir, embedder, collection=collection)
