"""Công cụ kiểm tra kết nối và khởi tạo 4 lớp dịch vụ Cloud Free.

Kiến trúc:
- TiDB Cloud Starter (SQL): 22 bảng dữ liệu công ty + scheduler + audit_log hash-chain
- Neon PostgreSQL: LangGraph Checkpointer (`PostgresSaver`) + APScheduler jobstore
- Vector DB (`pgvector` trên Neon hoặc Qdrant Cloud): Vector RAG `BAAI/bge-m3` (`kb_chunks`)
- Object Storage chuẩn S3 (Neon Object Storage, Cloudflare R2, Tigris, B2): Hoá đơn PDF/PNG, trace & audit

Cách chạy:
  python scripts/cloud_setup.py --check
  python scripts/cloud_setup.py --init
  python scripts/cloud_setup.py --migrate
  python scripts/cloud_setup.py --init --only pgvector,s3
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ALL_SERVICES = ("tidb", "neon", "vector", "storage")
_ALIASES = {
    "qdrant": "qdrant",
    "pgvector": "pgvector",
    "vector": "vector",
    "r2": "r2",
    "s3": "s3",
    "storage": "storage",
}


def _resolve_vector_backend(choice: str) -> str:
    if choice in {"qdrant", "pgvector"}:
        return choice
    explicit = os.getenv("OPSAGENT_VECTOR_BACKEND", "").strip().lower()
    if explicit in {"qdrant", "pgvector"}:
        return explicit
    if os.getenv("QDRANT_URL", "").strip():
        return "qdrant"
    if os.getenv("NEON_DATABASE_URL", "").strip():
        return "pgvector"
    return "pgvector"


def _resolve_storage_backend(choice: str) -> str:
    if choice in {"r2", "s3"}:
        return choice
    if os.getenv("S3_ENDPOINT_URL", "").strip() or os.getenv("S3_BUCKET", "").strip():
        return "s3"
    return "r2"


def check_services(selected: list[str]) -> dict[str, tuple[bool, str]]:
    results: dict[str, tuple[bool, str]] = {}

    for item in selected:
        if item == "tidb":
            if not os.getenv("TIDB_DATABASE_URL", "").strip():
                results[item] = (False, "Chưa cấu hình TIDB_DATABASE_URL trong .env")
            else:
                try:
                    from opsagent.core.cloud_db import ping_tidb

                    info = ping_tidb()
                    results[item] = (True, f"OK — database={info['database']}, version={info['version']}")
                except Exception as exc:  # noqa: BLE001
                    results[item] = (False, f"Lỗi kết nối TiDB: {exc}")

        elif item == "neon":
            if not os.getenv("NEON_DATABASE_URL", "").strip():
                results[item] = (False, "Chưa cấu hình NEON_DATABASE_URL trong .env")
            else:
                try:
                    from opsagent.core.checkpointer import ping_neon_postgres

                    info = ping_neon_postgres()
                    mb = info["size_bytes"] / (1024 * 1024)
                    results[item] = (True, f"OK — {info['version']}, dung lượng hiện dùng {mb:.2f} MB")
                except Exception as exc:  # noqa: BLE001
                    results[item] = (False, f"Lỗi kết nối Neon Postgres: {exc}")

        elif item in {"vector", "qdrant", "pgvector"}:
            backend = _resolve_vector_backend(item)
            if backend == "qdrant":
                url = os.getenv("QDRANT_URL", "").strip()
                if not url:
                    results[item] = (False, "Chưa cấu hình QDRANT_URL / QDRANT_API_KEY trong .env")
                else:
                    try:
                        from qdrant_client import QdrantClient

                        client = QdrantClient(url=url, api_key=os.getenv("QDRANT_API_KEY", "").strip() or None)
                        cols = [c.name for c in client.get_collections().collections]
                        results[item] = (True, f"OK (qdrant) — collections={cols}")
                    except Exception as exc:  # noqa: BLE001
                        results[item] = (False, f"Lỗi kết nối Qdrant Cloud: {exc}")
            else:
                dsn = os.getenv("NEON_DATABASE_URL", "").strip()
                if not dsn:
                    results[item] = (False, "Chưa cấu hình NEON_DATABASE_URL cho pgvector trong .env")
                else:
                    try:
                        import psycopg

                        from opsagent.rag.store import _COLLECTION_RE

                        col = (
                            os.getenv("PGVECTOR_COLLECTION", "").strip()
                            or os.getenv("QDRANT_COLLECTION", "").strip()
                            or "kb_chunks"
                        )
                        if not _COLLECTION_RE.fullmatch(col):
                            raise ValueError(f"Tên collection không hợp lệ: {col!r}")
                        with psycopg.connect(dsn) as conn:
                            ext = conn.execute(
                                "SELECT default_version, installed_version "
                                "FROM pg_available_extensions WHERE name = 'vector'"
                            ).fetchone()
                            has_tbl = conn.execute("SELECT to_regclass(%s)", (f"pgvec_{col}",)).fetchone()
                            cnt = 0
                            if has_tbl and has_tbl[0]:
                                row_cnt = conn.execute(f"SELECT COUNT(*) FROM pgvec_{col}").fetchone()
                                cnt = int(row_cnt[0]) if row_cnt else 0
                        ver = (ext[1] or ext[0]) if ext else "missing"
                        results[item] = (
                            bool(ext),
                            f"OK (neon pgvector {ver}) — collection={col}, chunks={cnt}",
                        )
                    except Exception as exc:  # noqa: BLE001
                        results[item] = (False, f"Lỗi kết nối Neon pgvector: {exc}")

        elif item in {"storage", "r2", "s3"}:
            backend = _resolve_storage_backend(item)
            try:
                from opsagent.core.storage import get_object_storage

                storage = get_object_storage(backend=backend)
                storage.ping()
                keys = storage.list_keys()
                results[item] = (True, f"OK ({backend}) — bucket={storage.bucket}, objects={len(keys)}")
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi kết nối Object Storage ({backend}): {exc}")

    return results


def _ingest_vector(item: str, *, embedder_name: str | None = None) -> tuple[bool, str]:
    backend = _resolve_vector_backend(item)
    try:
        from opsagent.rag.embeddings import get_embedder
        from opsagent.rag.ingest import DEFAULT_KB_DIR, DEFAULT_STORE_DIR, ingest
        from opsagent.rag.store import get_kb_store

        embedder = get_embedder(embedder_name)
        store = get_kb_store(DEFAULT_STORE_DIR, embedder, backend=backend)
        stats = ingest(DEFAULT_KB_DIR, store)
        return (
            True,
            f"Đã nạp {stats['documents']} tài liệu / {stats['chunks']} chunk ({embedder.name}) lên {backend}",
        )
    except Exception as exc:  # noqa: BLE001
        return (False, f"Lỗi nạp Vector DB ({backend}): {exc}")


def init_services(selected: list[str], *, embedder_name: str | None = None) -> dict[str, tuple[bool, str]]:
    results: dict[str, tuple[bool, str]] = {}

    for item in selected:
        if item == "tidb":
            try:
                from opsagent.core.cloud_db import (
                    append_tidb_audit,
                    create_tidb_engine,
                    seed_company_to_tidb,
                    verify_tidb_audit,
                )

                engine = create_tidb_engine()
                try:
                    counts = seed_company_to_tidb(engine, ROOT / "data" / "company")
                    append_tidb_audit(
                        engine,
                        run_id="cloud_init",
                        user_id="system",
                        agent="cloud_setup",
                        tool="seed_company_to_tidb",
                        resource="company.seed",
                        action="write",
                        decision="allow",
                        reason="initial_cloud_seed",
                    )
                    chain = verify_tidb_audit(engine)
                    total_rows = sum(counts.values())
                    results[item] = (
                        bool(chain["ok"]),
                        f"Đã tạo {len(counts)} bảng + nạp {total_rows} bản ghi; "
                        f"audit hash-chain ok={chain['ok']} ({chain['lines']} dòng)",
                    )
                finally:
                    engine.dispose()
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi khởi tạo TiDB: {exc}")

        elif item == "neon":
            try:
                from opsagent.core.checkpointer import ping_neon_postgres

                info = ping_neon_postgres()
                results[item] = (True, f"Đã khởi tạo bảng checkpoint LangGraph trên Neon ({info['version']})")
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi khởi tạo Neon Postgres: {exc}")

        elif item in {"vector", "qdrant", "pgvector"}:
            results[item] = _ingest_vector(item, embedder_name=embedder_name)

        elif item in {"storage", "r2", "s3"}:
            backend = _resolve_storage_backend(item)
            try:
                from opsagent.core.storage import get_object_storage, sync_directory_to_storage

                storage = get_object_storage(backend=backend)
                inv_count = sync_directory_to_storage(storage, ROOT / "data" / "invoices", "invoices")
                trace_count = sync_directory_to_storage(storage, ROOT / "traces" / "samples", "traces/samples")
                audit_file = ROOT / "audit" / "audit.jsonl"
                audit_uploaded = 0
                if audit_file.is_file():
                    storage.put_file("audit/audit.jsonl", audit_file, content_type="application/x-ndjson")
                    audit_uploaded = 1
                results[item] = (
                    True,
                    f"Đã đồng bộ {inv_count} hoá đơn, {trace_count} trace mẫu, "
                    f"{audit_uploaded} audit log lên {backend} ({storage.bucket})",
                )
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi đồng bộ Object Storage ({backend}): {exc}")

    return results


def migrate_services(selected: list[str], *, embedder_name: str | None = None) -> dict[str, tuple[bool, str]]:
    """Chuyển toàn bộ dữ liệu dự án hiện tại (var/*.db, checkpoints, traces, audit, data) lên cloud."""
    results: dict[str, tuple[bool, str]] = {}

    for item in selected:
        if item == "tidb":
            try:
                from opsagent.core.cloud_db import create_tidb_engine, migrate_runtime_to_tidb

                engine = create_tidb_engine()
                try:
                    counts = migrate_runtime_to_tidb(
                        engine,
                        db_dir=ROOT / "var",
                        company_dir=ROOT / "data" / "company",
                        audit_file=ROOT / "audit" / "audit.jsonl",
                    )
                    total_rows = sum(counts.values())
                    results[item] = (
                        True,
                        f"Đã đồng bộ {len(counts)} bảng ({total_rows} bản ghi, gồm "
                        f"{counts.get('audit_log', 0)} dòng audit hash-chain) lên TiDB",
                    )
                finally:
                    engine.dispose()
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi chuyển dữ liệu lên TiDB: {exc}")

        elif item == "neon":
            try:
                from opsagent.core.checkpointer import migrate_sqlite_checkpoints_to_postgres

                cp_files = [
                    ROOT / "var" / "checkpoints.db",
                    ROOT / "var" / "uc03" / "checkpoints.db",
                    ROOT / "var" / "uc04" / "checkpoints.db",
                ]
                stats = migrate_sqlite_checkpoints_to_postgres(cp_files, reset_existing=True)
                results[item] = (
                    True,
                    f"Đã chuyển {stats['checkpoints']} checkpoint / {stats['writes']} writes "
                    f"({stats['threads']} thread) lên Neon Postgres",
                )
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi chuyển checkpoint lên Neon: {exc}")

        elif item in {"vector", "qdrant", "pgvector"}:
            results[item] = _ingest_vector(item, embedder_name=embedder_name)

        elif item in {"storage", "r2", "s3"}:
            backend = _resolve_storage_backend(item)
            try:
                from opsagent.core.storage import get_object_storage, sync_directory_to_storage

                storage = get_object_storage(backend=backend)
                inv_count = sync_directory_to_storage(storage, ROOT / "data" / "invoices", "invoices")
                company_count = sync_directory_to_storage(storage, ROOT / "data" / "company", "company")
                hr_count = sync_directory_to_storage(storage, ROOT / "data" / "hr", "hr")
                kb_count = sync_directory_to_storage(storage, ROOT / "data" / "kb", "kb")
                trace_count = sync_directory_to_storage(storage, ROOT / "traces", "traces")
                audit_count = 0
                for key, path in (
                    ("audit/audit.jsonl", ROOT / "audit" / "audit.jsonl"),
                    ("uc04/audit.jsonl", ROOT / "var" / "uc04" / "audit.jsonl"),
                ):
                    if path.is_file():
                        storage.put_file(key, path, content_type="application/x-ndjson")
                        audit_count += 1
                total = inv_count + company_count + hr_count + kb_count + trace_count + audit_count
                results[item] = (
                    True,
                    f"Đã đồng bộ {total} tệp (invoices={inv_count}, company={company_count}, "
                    f"hr={hr_count}, kb={kb_count}, traces={trace_count}, audit={audit_count}) "
                    f"lên {backend} ({storage.bucket})",
                )
            except Exception as exc:  # noqa: BLE001
                results[item] = (False, f"Lỗi đồng bộ Object Storage ({backend}): {exc}")

    return results


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Kiểm tra kết nối các dịch vụ cloud")
    mode.add_argument("--init", action="store_true", help="Tạo schema, seed dữ liệu mẫu, ingest vector và đồng bộ tệp")
    mode.add_argument(
        "--migrate",
        action="store_true",
        help="Chuyển toàn bộ dữ liệu thực tế hiện có (var/*.db, checkpoints, traces, audit, data) lên cloud",
    )
    parser.add_argument(
        "--only",
        default=",".join(ALL_SERVICES),
        help="Danh sách dịch vụ (tidb,neon,vector|pgvector|qdrant,storage|s3|r2)",
    )
    parser.add_argument(
        "--embedder",
        default=None,
        help="Ghi đè model embedding khi nạp Vector DB (mặc định theo .env)",
    )
    args = parser.parse_args()

    valid = set(ALL_SERVICES) | set(_ALIASES)
    selected = [s.strip().lower() for s in args.only.split(",") if s.strip()]
    invalid = set(selected) - valid
    if invalid:
        print(f"Dịch vụ không hợp lệ: {sorted(invalid)}. Chọn trong {sorted(valid)}.", file=sys.stderr)
        return 2

    if args.check:
        results = check_services(selected)
    elif args.init:
        results = init_services(selected, embedder_name=args.embedder)
    else:
        results = migrate_services(selected, embedder_name=args.embedder)
    all_ok = True
    for name in selected:
        if name not in results:
            continue
        ok, msg = results[name]
        icon = "OK  " if ok else "FAIL"
        print(f"[{icon}] {name:<8} : {msg}")
        if not ok:
            all_ok = False
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
