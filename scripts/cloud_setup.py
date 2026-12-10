"""Công cụ kiểm tra kết nối và khởi tạo 4 dịch vụ Cloud Free (~40 GB miễn phí).

Kiến trúc:
- TiDB Cloud Starter (25 GiB SQL): 22 bảng dữ liệu công ty + scheduler + audit_log hash-chain
- Neon PostgreSQL (1 GB): LangGraph Checkpointer (`PostgresSaver`) + APScheduler jobstore
- Qdrant Cloud (4 GB disk / 1 GB RAM): Vector RAG `BAAI/bge-m3` (`kb_chunks`)
- Cloudflare R2 (10 GB, 0 egress): Hoá đơn PDF/PNG (`data/invoices/`), trace mẫu và backup audit

Cách chạy:
  python scripts/cloud_setup.py --check
  python scripts/cloud_setup.py --init
  python scripts/cloud_setup.py --init --only qdrant,r2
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

ALL_SERVICES = ("tidb", "neon", "qdrant", "r2")


def check_services(selected: set[str]) -> dict[str, tuple[bool, str]]:
    results: dict[str, tuple[bool, str]] = {}

    if "tidb" in selected:
        if not os.getenv("TIDB_DATABASE_URL", "").strip():
            results["tidb"] = (False, "Chưa cấu hình TIDB_DATABASE_URL trong .env")
        else:
            try:
                from opsagent.core.cloud_db import ping_tidb

                info = ping_tidb()
                results["tidb"] = (True, f"OK — database={info['database']}, version={info['version']}")
            except Exception as exc:  # noqa: BLE001
                results["tidb"] = (False, f"Lỗi kết nối TiDB: {exc}")

    if "neon" in selected:
        if not os.getenv("NEON_DATABASE_URL", "").strip():
            results["neon"] = (False, "Chưa cấu hình NEON_DATABASE_URL trong .env")
        else:
            try:
                from opsagent.core.checkpointer import ping_neon_postgres

                info = ping_neon_postgres()
                mb = info["size_bytes"] / (1024 * 1024)
                results["neon"] = (True, f"OK — {info['version']}, dung lượng hiện dùng {mb:.2f} MB")
            except Exception as exc:  # noqa: BLE001
                results["neon"] = (False, f"Lỗi kết nối Neon Postgres: {exc}")

    if "qdrant" in selected:
        url = os.getenv("QDRANT_URL", "").strip()
        if not url:
            results["qdrant"] = (False, "Chưa cấu hình QDRANT_URL / QDRANT_API_KEY trong .env")
        else:
            try:
                from qdrant_client import QdrantClient

                client = QdrantClient(url=url, api_key=os.getenv("QDRANT_API_KEY", "").strip() or None)
                cols = [c.name for c in client.get_collections().collections]
                results["qdrant"] = (True, f"OK — collections={cols}")
            except Exception as exc:  # noqa: BLE001
                results["qdrant"] = (False, f"Lỗi kết nối Qdrant Cloud: {exc}")

    if "r2" in selected:
        if not os.getenv("R2_ENDPOINT_URL", "").strip() or not os.getenv("R2_BUCKET", "").strip():
            results["r2"] = (
                False,
                "Chưa cấu hình R2_ENDPOINT_URL / R2_BUCKET / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY",
            )
        else:
            try:
                from opsagent.core.storage import get_object_storage

                storage = get_object_storage(backend="r2")
                storage.ping()
                keys = storage.list_keys()
                results["r2"] = (True, f"OK — bucket={storage.bucket}, objects={len(keys)}")
            except Exception as exc:  # noqa: BLE001
                results["r2"] = (False, f"Lỗi kết nối Cloudflare R2: {exc}")

    return results


def init_services(selected: set[str], *, embedder_name: str | None = None) -> dict[str, tuple[bool, str]]:
    results: dict[str, tuple[bool, str]] = {}

    if "tidb" in selected:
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
                results["tidb"] = (
                    bool(chain["ok"]),
                    f"Đã tạo {len(counts)} bảng + nạp {total_rows} bản ghi; "
                    f"audit hash-chain ok={chain['ok']} ({chain['lines']} dòng)",
                )
            finally:
                engine.dispose()
        except Exception as exc:  # noqa: BLE001
            results["tidb"] = (False, f"Lỗi khởi tạo TiDB: {exc}")

    if "neon" in selected:
        try:
            from opsagent.core.checkpointer import ping_neon_postgres

            info = ping_neon_postgres()
            results["neon"] = (True, f"Đã khởi tạo bảng checkpoint LangGraph trên Neon ({info['version']})")
        except Exception as exc:  # noqa: BLE001
            results["neon"] = (False, f"Lỗi khởi tạo Neon Postgres: {exc}")

    if "qdrant" in selected:
        try:
            from opsagent.rag.embeddings import get_embedder
            from opsagent.rag.ingest import DEFAULT_KB_DIR, DEFAULT_STORE_DIR, ingest
            from opsagent.rag.store import get_kb_store

            embedder = get_embedder(embedder_name)
            store = get_kb_store(DEFAULT_STORE_DIR, embedder, backend="qdrant")
            stats = ingest(DEFAULT_KB_DIR, store)
            results["qdrant"] = (
                True,
                f"Đã nạp {stats['documents']} tài liệu / {stats['chunks']} chunk ({embedder.name}) lên Qdrant Cloud",
            )
        except Exception as exc:  # noqa: BLE001
            results["qdrant"] = (False, f"Lỗi nạp Qdrant Cloud: {exc}")

    if "r2" in selected:
        try:
            from opsagent.core.storage import get_object_storage, sync_directory_to_storage

            storage = get_object_storage(backend="r2")
            inv_count = sync_directory_to_storage(storage, ROOT / "data" / "invoices", "invoices")
            trace_count = sync_directory_to_storage(storage, ROOT / "traces" / "samples", "traces/samples")
            audit_file = ROOT / "audit" / "audit.jsonl"
            audit_uploaded = 0
            if audit_file.is_file():
                storage.put_file("audit/audit.jsonl", audit_file, content_type="application/x-ndjson")
                audit_uploaded = 1
            results["r2"] = (
                True,
                f"Đã đồng bộ {inv_count} hoá đơn, {trace_count} trace mẫu, "
                f"{audit_uploaded} audit log lên R2 ({storage.bucket})",
            )
        except Exception as exc:  # noqa: BLE001
            results["r2"] = (False, f"Lỗi đồng bộ Cloudflare R2: {exc}")

    return results


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Kiểm tra kết nối các dịch vụ cloud")
    mode.add_argument("--init", action="store_true", help="Tạo schema, seed dữ liệu, ingest vector và đồng bộ tệp")
    parser.add_argument(
        "--only",
        default=",".join(ALL_SERVICES),
        help="Danh sách dịch vụ cần chạy, phân tách dấu phẩy (tidb,neon,qdrant,r2)",
    )
    parser.add_argument("--embedder", default=None, help="Ghi đè model embedding khi nạp Qdrant (mặc định theo .env)")
    args = parser.parse_args()

    selected = {s.strip().lower() for s in args.only.split(",") if s.strip()}
    invalid = selected - set(ALL_SERVICES)
    if invalid:
        print(f"Dịch vụ không hợp lệ: {sorted(invalid)}. Chọn trong {ALL_SERVICES}.", file=sys.stderr)
        return 2

    results = check_services(selected) if args.check else init_services(selected, embedder_name=args.embedder)
    all_ok = True
    for name in ALL_SERVICES:
        if name not in results:
            continue
        ok, msg = results[name]
        icon = "OK  " if ok else "FAIL"
        print(f"[{icon}] {name:<6} : {msg}")
        if not ok:
            all_ok = False
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
