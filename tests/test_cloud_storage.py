"""Unit tests cho lớp lưu trữ Cloud Free (Qdrant, Cloudflare R2, Neon checkpointer, TiDB SQL)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from opsagent.core.checkpointer import open_checkpointer, resolve_postgres_url
from opsagent.core.cloud_db import (
    append_tidb_audit,
    ensure_tidb_schema,
    normalize_tidb_url,
    seed_company_to_tidb,
    sqlite_ddl_to_mysql,
    verify_tidb_audit,
)
from opsagent.core.storage import LocalObjectStorage, R2ObjectStorage, sync_directory_to_storage
from opsagent.rag.access import access_where
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.schemas import KbChunk
from opsagent.rag.store import EmbeddingModelMismatch, QdrantKbStore


def _make_chunk(chunk_id: str, doc_id: str, text_val: str, *, access_level: str = "internal", department: str = "hr"):
    return KbChunk(
        chunk_id=chunk_id,
        doc_id=doc_id,
        title=f"Tài liệu {doc_id}",
        department=department,
        access_level=access_level,
        version="2026.1",
        status="active",
        effective_date=date(2026, 1, 1),
        section="Điều 1",
        heading_path=["Điều 1"],
        text=text_val,
    )


def test_qdrant_kb_store_crud_rbac_and_hybrid_search():
    qdrant_client = pytest.importorskip("qdrant_client")
    client = qdrant_client.QdrantClient(":memory:")
    embedder = HashEmbedder()
    store = QdrantKbStore(embedder, client=client, collection="test_kb")

    pub_chunk = _make_chunk("hr-03#1", "hr-03", "Nhân viên chính thức có 12 ngày phép năm.", access_level="internal")
    sec_chunk = _make_chunk("hr-05#1", "hr-05", "Khung lương quản lý quán 18 triệu.", access_level="confidential")

    store.upsert_document("hr-03", [pub_chunk])
    store.upsert_document("hr-05", [sec_chunk])

    assert store.count() == 2
    assert store.doc_ids() == {"hr-03", "hr-05"}

    staff = SimpleNamespace(role="staff", department="ops")
    hr_mgr = SimpleNamespace(role="manager", department="hr")
    ops_mgr = SimpleNamespace(role="manager", department="ops")
    director = SimpleNamespace(role="director", department="ops")

    # Staff không được thấy tài liệu confidential
    staff_hits = store.query("khung lương quản lý", 5, where=access_where(staff))
    assert all(c.access_level != "confidential" for c in staff_hits)

    # Trưởng phòng HR thấy cả internal và confidential phòng HR
    mgr_chunks = store.all_chunks(where=access_where(hr_mgr))
    assert {c.doc_id for c in mgr_chunks} == {"hr-03", "hr-05"}

    # Trưởng phòng khác (ops) KHÔNG được thấy tài liệu confidential của phòng HR (kiểm nhánh $and department)
    ops_chunks = store.all_chunks(where=access_where(ops_mgr))
    assert {c.doc_id for c in ops_chunks} == {"hr-03"}
    ops_hits = store.query("khung lương quản lý", 5, where=access_where(ops_mgr))
    assert all(c.doc_id != "hr-05" for c in ops_hits)

    # Giám đốc thấy toàn bộ qua HybridRetriever
    retriever = HybridRetriever(store, NoRerank())
    hits = retriever.search(director, "phép năm nhân viên chính thức", k=3)
    assert hits and hits[0].chunk.doc_id == "hr-03"

    # Kiểm phát hiện đổi embedding model
    other = HashEmbedder()
    other.name = "other-embedder"

    with pytest.raises(EmbeddingModelMismatch):
        QdrantKbStore(other, client=client, collection="test_kb")

    # Xoá document
    store.delete_document("hr-05")
    assert store.doc_ids() == {"hr-03"}


def test_local_and_r2_object_storage(tmp_path: Path):
    local = LocalObjectStorage(tmp_path / "objs")
    uri = local.put_bytes("invoices/inv_1.pdf", b"%PDF-1.4 sample")
    assert uri == "local://invoices/inv_1.pdf"
    assert local.exists("invoices/inv_1.pdf") is True
    assert local.get_bytes("invoices/inv_1.pdf") == b"%PDF-1.4 sample"
    assert local.list_keys("invoices") == ["invoices/inv_1.pdf"]

    with pytest.raises(ValueError):
        local.put_bytes("../escape.txt", b"bad")

    # Sync cả thư mục
    src = tmp_path / "src_dir"
    src.mkdir()
    (src / "a.txt").write_text("hello", encoding="utf-8")
    assert sync_directory_to_storage(local, src, "backup") == 1
    assert local.exists("backup/a.txt")

    # R2ObjectStorage với mock S3 client
    bucket_data: dict[str, bytes] = {}

    class _FakeS3:
        def put_object(self, *, Bucket, Key, Body, **kwargs):
            _ = (Bucket, kwargs)
            bucket_data[Key] = Body

        def get_object(self, *, Bucket, Key):
            _ = Bucket
            return {"Body": SimpleNamespace(read=lambda: bucket_data[Key])}

        def head_object(self, *, Bucket, Key):
            _ = Bucket
            if Key not in bucket_data:
                raise KeyError(Key)
            return {}

        def list_objects_v2(self, *, Bucket, Prefix="", **kwargs):
            _ = (Bucket, kwargs)
            matched = [{"Key": k} for k in sorted(bucket_data) if k.startswith(Prefix)]
            return {"Contents": matched, "IsTruncated": False}

        def delete_object(self, *, Bucket, Key):
            _ = Bucket
            bucket_data.pop(Key, None)

        def head_bucket(self, *, Bucket):
            _ = Bucket
            return {}

    r2 = R2ObjectStorage(
        endpoint_url="https://example.r2.cloudflarestorage.com",
        bucket="gomoc-demo",
        access_key_id="ak",
        secret_access_key="sk",
        client=_FakeS3(),
    )
    assert r2.ping() is True
    assert r2.put_bytes("invoices/a.pdf", b"pdf-bytes") == "r2://gomoc-demo/invoices/a.pdf"
    assert r2.exists("invoices/a.pdf") is True
    assert r2.get_bytes("invoices/a.pdf") == b"pdf-bytes"
    assert r2.list_keys("invoices/") == ["invoices/a.pdf"]
    r2.delete("invoices/a.pdf")
    assert r2.exists("invoices/a.pdf") is False


def test_checkpointer_defaults_to_sqlite_unless_cloud_enabled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NEON_DATABASE_URL", "postgresql://user:pass@ep-demo.neon.tech/neondb")
    monkeypatch.delenv("OPSAGENT_USE_CLOUD_DB", raising=False)
    assert resolve_postgres_url() == ""

    saver, conn = open_checkpointer(tmp_path / "cp.db")
    try:
        assert saver is not None
        assert (tmp_path / "cp.db").is_file()
    finally:
        conn.close()

    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "1")
    assert resolve_postgres_url() == "postgresql://user:pass@ep-demo.neon.tech/neondb"


def test_tidb_ddl_conversion_url_normalization_seed_and_audit():
    clean_url, args = normalize_tidb_url("mysql://user:pw@gateway01.ap-southeast-1.prod.aws.tidbcloud.com:4000/test")
    assert clean_url.startswith("mysql+pymysql://")
    assert "ssl" in args

    sample_mysql = sqlite_ddl_to_mysql(
        "CREATE TABLE items (sku TEXT PRIMARY KEY, qty INTEGER NOT NULL, items_json TEXT NOT NULL)"
    )
    assert "CREATE TABLE IF NOT EXISTS items" in sample_mysql
    assert "sku VARCHAR(191) PRIMARY KEY" in sample_mysql
    assert "qty BIGINT NOT NULL" in sample_mysql
    assert "items_json LONGTEXT NOT NULL" in sample_mysql

    # Kiểm toàn bộ 22 bảng chuẩn đều chuyển đổi sạch không sót `TEXT` ở khoá chính/phụ
    from scripts.company_schema import SCHEMA

    for tbl, ddl in SCHEMA.items():
        converted = sqlite_ddl_to_mysql(ddl)
        assert "CREATE TABLE IF NOT EXISTS" in converted, tbl
        assert " TEXT " not in converted, f"{tbl} còn cột TEXT thô: {converted}"

    # Test end-to-end schema + seed + audit hash-chain trên SQLAlchemy SQLite in-memory
    engine = create_engine("sqlite:///:memory:", future=True)
    try:
        created = ensure_tidb_schema(engine)
        assert "employees" in created and "audit_log" in created

        counts = seed_company_to_tidb(engine)
        assert counts["employees"] == 35
        assert counts["branches"] == 7
        assert counts["items"] == 8

        append_tidb_audit(
            engine,
            run_id="r1",
            user_id="emp_001",
            agent="orchestrator",
            tool="policy",
            resource="hr.payroll",
            action="read",
            decision="allow",
            reason="rule:hr-payroll-read",
        )
        append_tidb_audit(
            engine,
            run_id="r2",
            user_id="emp_012",
            agent="orchestrator",
            tool="policy",
            resource="hr.payroll",
            action="read",
            decision="deny",
            reason="default_deny",
        )
        assert verify_tidb_audit(engine) == {"ok": True, "lines": 2, "bad_line": None, "error": None}

        # Giả lập sửa lén 1 dòng audit → verify phải phát hiện ngay
        with engine.begin() as conn:
            conn.execute(text("UPDATE audit_log SET decision = 'allow' WHERE run_id = 'r2'"))
        tampered = verify_tidb_audit(engine)
        assert tampered["ok"] is False
        assert tampered["bad_line"] == 2
    finally:
        engine.dispose()
