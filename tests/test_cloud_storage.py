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


def test_open_checkpointer_uses_checked_connection_pool_for_postgres(tmp_path: Path, monkeypatch):
    pg_mod = pytest.importorskip("langgraph.checkpoint.postgres")
    psycopg_pool = pytest.importorskip("psycopg_pool")

    captured: dict[str, object] = {}

    class _FakePool:
        check_connection = staticmethod(lambda conn: None)

        def __init__(self, conninfo, **kwargs):
            captured["conninfo"] = conninfo
            captured["kwargs"] = kwargs
            captured["closed"] = False

        def close(self):
            captured["closed"] = True

    class _FakeSaver:
        def __init__(self, conn):
            captured["saver_conn"] = conn
            captured["setup_called"] = False

        def setup(self):
            captured["setup_called"] = True

    monkeypatch.setattr(psycopg_pool, "ConnectionPool", _FakePool)
    monkeypatch.setattr(pg_mod, "PostgresSaver", _FakeSaver)

    saver, conn = open_checkpointer(tmp_path / "cp.db", postgres_url="postgresql://user:pass@ep-demo.neon.tech/neondb")
    try:
        assert isinstance(saver, _FakeSaver)
        assert isinstance(conn, _FakePool)
        assert captured["setup_called"] is True
        pool_kwargs = captured["kwargs"]
        assert isinstance(pool_kwargs, dict)
        assert pool_kwargs["check"] is psycopg_pool.ConnectionPool.check_connection
        assert pool_kwargs["kwargs"]["keepalives"] == 1
        assert pool_kwargs["kwargs"]["prepare_threshold"] == 0
    finally:
        conn.close()
    assert captured["closed"] is True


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
    # và không làm rụng `REFERENCES` ở mệnh đề `FOREIGN KEY (...)` cấp bảng.
    import re

    from scripts.company_schema import SCHEMA

    for tbl, ddl in SCHEMA.items():
        converted = sqlite_ddl_to_mysql(ddl)
        assert "CREATE TABLE IF NOT EXISTS" in converted, tbl
        assert " TEXT " not in converted, f"{tbl} còn cột TEXT thô: {converted}"
        for fk_match in re.finditer(r"FOREIGN\s+KEY\s*\([^)]+\)(.*)$", converted, flags=re.I | re.M):
            assert re.match(r"\s+REFERENCES\s+\w+\s*\([^)]+\)", fk_match.group(1), flags=re.I), (
                f"{tbl} bị mất REFERENCES sau FOREIGN KEY: {converted}"
            )
    assert "FOREIGN KEY (customer_id) REFERENCES customers (customer_id)" in sqlite_ddl_to_mysql(SCHEMA["orders"])

    # Test end-to-end schema + seed + audit hash-chain trên SQLAlchemy SQLite in-memory
    engine = create_engine("sqlite:///:memory:", future=True)
    try:
        created = ensure_tidb_schema(engine)
        assert "employees" in created and "audit_log" in created

        counts = seed_company_to_tidb(engine)
        assert counts["employees"] == 37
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


def test_pgvector_sql_filter_and_s3_config_resolution(monkeypatch):
    from opsagent.core.storage import _resolve_s3_config
    from opsagent.rag.store import chroma_where_to_sql

    staff = SimpleNamespace(role="staff", department="ops")
    hr_mgr = SimpleNamespace(role="manager", department="hr")
    director = SimpleNamespace(role="director", department="ops")

    assert chroma_where_to_sql(access_where(director)) == ("1 = 1", {})
    sql_staff, p_staff = chroma_where_to_sql(access_where(staff))
    assert "access_level IN (" in sql_staff and set(p_staff.values()) == {"public", "internal"}

    sql_mgr, p_mgr = chroma_where_to_sql(access_where(hr_mgr))
    assert "OR" in sql_mgr and "AND" in sql_mgr
    assert "hr" in p_mgr.values() and "confidential" in p_mgr.values()

    with pytest.raises(ValueError):
        chroma_where_to_sql({"id; DROP TABLE kb_chunks--": "x"})

    # Kiểm tra phân giải cấu hình S3_* thuần Python (không đòi hỏi cài boto3)
    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "1")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://br-demo.storage.c-5.ap-southeast-1.aws.neon.tech")
    monkeypatch.setenv("S3_BUCKET", "gomoc-ops")
    monkeypatch.setenv("S3_REGION", "ap-southeast-1")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "nak_test")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "nsk_test")
    endpoint, bucket, ak, sk, region, addr_style, scheme = _resolve_s3_config("auto")
    assert endpoint == "https://br-demo.storage.c-5.ap-southeast-1.aws.neon.tech"
    assert (bucket, ak, sk, region, addr_style, scheme) == (
        "gomoc-ops",
        "nak_test",
        "nsk_test",
        "ap-southeast-1",
        "path",
        "s3",
    )


def test_get_object_storage_s3_backend_with_boto3(tmp_path: Path, monkeypatch):
    pytest.importorskip("boto3")
    from opsagent.core.storage import get_object_storage

    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "1")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://br-demo.storage.c-5.ap-southeast-1.aws.neon.tech")
    monkeypatch.setenv("S3_BUCKET", "gomoc-ops")
    monkeypatch.setenv("S3_REGION", "ap-southeast-1")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "nak_test")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "nsk_test")
    store = get_object_storage(local_root=tmp_path / "objs")
    assert isinstance(store, R2ObjectStorage)
    assert store.bucket == "gomoc-ops"
    assert store.region_name == "ap-southeast-1"
    assert store.scheme == "s3"


def test_migrate_runtime_to_tidb_includes_scheduler_uc03_and_nullable_audit(tmp_path: Path):
    import json
    import sqlite3

    from opsagent.core.cloud_db import GENESIS_HASH, _audit_hash, migrate_runtime_to_tidb
    from scripts.seed import main as seed_main

    db_dir = tmp_path / "var"
    seed_main(db_dir=db_dir)

    with sqlite3.connect(db_dir / "approvals.db") as c:
        c.execute(
            "INSERT INTO approvals (approval_id, run_id, kind, title, payload_json, requested_by, "
            "approver_user_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "apr_runtime_1",
                "run_1",
                "leave_request",
                "Nghỉ phép",
                "{}",
                "emp_012",
                "emp_011",
                "approved",
                "2026-12-10",
            ),
        )
        c.commit()

    with sqlite3.connect(db_dir / "scheduler.db") as c:
        c.executescript(
            """
            CREATE TABLE scheduled_jobs (
                job_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, status TEXT NOT NULL,
                body TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE confirmations (
                confirmation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                body TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE job_runs (
                idempotency_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, job_id TEXT NOT NULL,
                period TEXT NOT NULL, status TEXT NOT NULL, lease_until TEXT, sections_done TEXT NOT NULL,
                scheduled_for TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, error TEXT
            );
            CREATE TABLE job_deliveries (
                dedupe_key TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL, user_id TEXT NOT NULL, status TEXT NOT NULL
            );
            INSERT INTO scheduled_jobs VALUES ('j1', 'emp_011', 'active', '{}', '2026-12-10');
            INSERT INTO job_runs VALUES ('j1:W43', 'r1', 'j1', 'W43', 'sent', NULL, '[]', 't0', 't1', 't2', NULL);
            INSERT INTO job_deliveries VALUES ('j1:W43:emp_011', 'j1:W43', 'emp_011', 'sent');
            """
        )

    (db_dir / "uc03").mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_dir / "uc03" / "hr.db") as c:
        c.executescript(
            """
            CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE employees (employee_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            INSERT INTO metadata VALUES ('initialized', '1');
            INSERT INTO employees VALUES ('emp_012', '{}');
            """
        )

    rec1_body = {
        "ts": "2026-12-10T00:00:00+00:00",
        "run_id": "r1",
        "user_id": "emp_012",
        "agent": None,
        "tool": "api:audit_query",
        "resource": "audit.log",
        "action": "read",
        "decision": "deny",
        "reason": "default_deny",
        "prev_hash": GENESIS_HASH,
    }
    rec1 = {**rec1_body, "hash": _audit_hash(rec1_body, GENESIS_HASH)}
    audit_file = tmp_path / "audit.jsonl"
    audit_file.write_text(json.dumps(rec1, ensure_ascii=False) + "\n", encoding="utf-8")

    engine = create_engine("sqlite:///:memory:", future=True)
    try:
        counts = migrate_runtime_to_tidb(engine, db_dir=db_dir, audit_file=audit_file)
        assert counts["approvals"] >= 3
        assert counts["scheduled_jobs"] == 1
        assert counts["job_runs"] == 1
        assert counts["job_deliveries"] == 1
        assert counts["uc03_hr_metadata"] == 1
        assert counts["uc03_hr_employees"] == 1
        assert counts["audit_log"] == 1
        assert verify_tidb_audit(engine) == {"ok": True, "lines": 1, "bad_line": None, "error": None}
    finally:
        engine.dispose()
