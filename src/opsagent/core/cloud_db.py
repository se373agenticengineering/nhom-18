"""Tầng kết nối và đồng bộ SQL lên TiDB Cloud Starter (MySQL 8 tương thích, miễn phí 25 GiB).

Chuyển đổi schema chuẩn của công ty hư cấu (`scripts/company_schema.py`) sang DDL tương thích MySQL/TiDB,
cùng các bảng vận hành (`scheduled_jobs`, `confirmations`, `job_runs`, `job_deliveries`, `audit_log`),
hỗ trợ kết nối TLS bắt buộc của TiDB Cloud Serverless và giữ chế độ SQLite cục bộ cho test offline.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parents[3]
GENESIS_HASH = "0" * 64

# Thứ tự tạo bảng theo quan hệ khoá ngoại (bảng cha trước, bảng con sau).
SEED_TABLE_ORDER: tuple[str, ...] = (
    "company",
    "branches",
    "employees",
    "departments",
    "suppliers",
    "items",
    "products",
    "customers",
    "orders",
    "stocks",
    "stock_requests",
    "purchase_orders",
    "receipts",
    "invoices",
    "entries",
    "payment_requests",
    "shifts",
    "attendance",
    "leave_balance",
    "leave_requests",
    "payroll",
    "approvals",
)

# Các bảng bổ sung phục vụ UC-06 (scheduler) và UC-09 (audit log hash-chain trên cloud).
EXTRA_CLOUD_TABLES: dict[str, str] = {
    "scheduled_jobs": """
        CREATE TABLE IF NOT EXISTS scheduled_jobs (
            job_id VARCHAR(191) PRIMARY KEY,
            owner_id VARCHAR(191) NOT NULL,
            status VARCHAR(64) NOT NULL,
            body LONGTEXT NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            INDEX idx_scheduled_jobs_owner (owner_id)
        )
    """,
    "confirmations": """
        CREATE TABLE IF NOT EXISTS confirmations (
            confirmation_id VARCHAR(191) PRIMARY KEY,
            owner_id VARCHAR(191) NOT NULL,
            body LONGTEXT NOT NULL,
            status VARCHAR(64) NOT NULL DEFAULT 'pending',
            created_at VARCHAR(64) NOT NULL
        )
    """,
    "job_runs": """
        CREATE TABLE IF NOT EXISTS job_runs (
            run_id VARCHAR(191) PRIMARY KEY,
            job_id VARCHAR(191) NOT NULL,
            period VARCHAR(64) NOT NULL,
            status VARCHAR(64) NOT NULL,
            lease_until VARCHAR(64),
            updated_at VARCHAR(64) NOT NULL,
            detail LONGTEXT,
            UNIQUE KEY uq_job_runs_job_period (job_id, period)
        )
    """,
    "job_deliveries": """
        CREATE TABLE IF NOT EXISTS job_deliveries (
            job_id VARCHAR(191) NOT NULL,
            period VARCHAR(64) NOT NULL,
            recipient VARCHAR(191) NOT NULL,
            status VARCHAR(64) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            PRIMARY KEY (job_id, period, recipient)
        )
    """,
    "audit_log": """
        CREATE TABLE IF NOT EXISTS audit_log (
            seq BIGINT AUTO_INCREMENT PRIMARY KEY,
            ts VARCHAR(64) NOT NULL,
            run_id VARCHAR(191) NOT NULL,
            user_id VARCHAR(191),
            agent VARCHAR(64) NOT NULL,
            tool VARCHAR(128) NOT NULL,
            resource VARCHAR(128) NOT NULL,
            action VARCHAR(64) NOT NULL,
            decision VARCHAR(32) NOT NULL,
            reason VARCHAR(255) NOT NULL,
            prev_hash VARCHAR(64) NOT NULL,
            hash VARCHAR(64) NOT NULL,
            INDEX idx_audit_run_id (run_id),
            INDEX idx_audit_user_ts (user_id, ts)
        )
    """,
}

_LONG_TEXT_COLS = {"items_json", "payload_json", "description", "reason", "decision_note", "address", "file_path"}


def sqlite_ddl_to_mysql(ddl: str) -> str:
    """Chuyển 1 câu CREATE TABLE từ SQLite sang DDL tương thích MySQL 8 / TiDB Cloud."""
    sql = re.sub(r"\bCREATE\s+TABLE\s+(?!IF\s+NOT\s+EXISTS)", "CREATE TABLE IF NOT EXISTS ", ddl.strip(), flags=re.I)
    # Bỏ inline `REFERENCES tbl(col)` trong định nghĩa cột vì TiDB/MySQL yêu cầu cú pháp FOREIGN KEY chuẩn
    # và các khoá chính đã chuyển sang VARCHAR(191).
    sql = re.sub(r"\s+REFERENCES\s+[A-Za-z0-9_]+\s*\([^)]+\)", "", sql, flags=re.I)

    def _replace_text_col(match: re.Match[str]) -> str:
        prefix, col_name, rest = match.groups()
        col_type = "LONGTEXT" if col_name.lower() in _LONG_TEXT_COLS else "VARCHAR(191)"
        if col_type == "LONGTEXT" and re.search(r"\bDEFAULT\b", rest, flags=re.I):
            col_type = "VARCHAR(255)"
        return f"{prefix}{col_name} {col_type}{rest}"

    sql = re.sub(r"([,(]\s*)([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\b([^,)]*)", _replace_text_col, sql)
    sql = re.sub(r"\bINTEGER\b", "BIGINT", sql)
    return sql


def normalize_tidb_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    """Chuẩn hoá URL kết nối TiDB Cloud sang driver `mysql+pymysql` kèm cấu hình SSL an toàn."""
    url = raw_url.strip()
    if not url:
        raise ValueError("Thiếu biến môi trường TIDB_DATABASE_URL.")
    if url.startswith("mysql://"):
        url = "mysql+pymysql://" + url[len("mysql://") :]
    elif url.startswith("tidb://"):
        url = "mysql+pymysql://" + url[len("tidb://") :]

    parts = urlsplit(url)
    query_pairs = dict(parse_qsl(parts.query, keep_blank_values=True))
    ssl_ca = query_pairs.pop("ssl-ca", None) or query_pairs.pop("ssl_ca", None) or os.getenv("TIDB_SSL_CA", "").strip()
    ssl_mode = query_pairs.pop("ssl-mode", None) or query_pairs.pop("ssl_mode", None) or ""
    clean_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), parts.fragment))

    connect_args: dict[str, Any] = {}
    is_mysql = parts.scheme.startswith("mysql")
    needs_tls = is_mysql and (
        bool(ssl_ca)
        or "tidbcloud.com" in (parts.hostname or "").lower()
        or ssl_mode.upper() in {"REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY"}
    )
    if needs_tls:
        if ssl_ca and Path(ssl_ca).is_file():
            ctx = ssl.create_default_context(cafile=ssl_ca)
        else:
            ctx = ssl.create_default_context()
        connect_args["ssl"] = ctx

    return clean_url, connect_args


def create_tidb_engine(url: str | None = None) -> Engine:
    """Tạo SQLAlchemy Engine kết nối TiDB Cloud (hoặc SQLite URL khi chạy test)."""
    raw = (url or os.getenv("TIDB_DATABASE_URL", "")).strip()
    clean_url, connect_args = normalize_tidb_url(raw)
    return create_engine(clean_url, connect_args=connect_args, pool_pre_ping=True, future=True)


def ensure_tidb_schema(engine: Engine) -> list[str]:
    """Tạo đầy đủ 22 bảng dữ liệu công ty và các bảng scheduler/audit trên TiDB (hoặc SQLite test)."""
    from scripts.company_schema import SCHEMA

    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    created: list[str] = []
    with engine.begin() as conn:
        if is_mysql:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for table in SEED_TABLE_ORDER:
                ddl = SCHEMA[table]
                stmt = (
                    sqlite_ddl_to_mysql(ddl)
                    if is_mysql
                    else re.sub(
                        r"\bCREATE\s+TABLE\s+(?!IF\s+NOT\s+EXISTS)",
                        "CREATE TABLE IF NOT EXISTS ",
                        ddl.strip(),
                        flags=re.I,
                    )
                )
                conn.execute(text(stmt))
                created.append(table)

            for table, mysql_ddl in EXTRA_CLOUD_TABLES.items():
                if is_mysql:
                    conn.execute(text(mysql_ddl))
                else:
                    sqlite_stmt = mysql_ddl.replace(
                        "BIGINT AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT"
                    ).replace("LONGTEXT", "TEXT")
                    sqlite_stmt = re.sub(r",?\s*\bINDEX\s+\w+\s*\([^)]+\)", "", sqlite_stmt)
                    sqlite_stmt = re.sub(r",\s*UNIQUE\s+KEY\s+\w+\s*(\([^)]+\))", r", UNIQUE \1", sqlite_stmt)
                    conn.execute(text(sqlite_stmt))
                created.append(table)
        finally:
            if is_mysql:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return created


def seed_company_to_tidb(engine: Engine, source: Path | str | None = None) -> dict[str, int]:
    """Nạp tái lập toàn bộ dữ liệu công ty hư cấu từ `data/company/` lên TiDB Cloud."""
    from scripts.seed import load_data

    src_dir = Path(source or ROOT / "data" / "company")
    data = load_data(src_dir)
    ensure_tidb_schema(engine)

    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    counts: dict[str, int] = {}
    with engine.begin() as conn:
        if is_mysql:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for table in reversed(SEED_TABLE_ORDER):
                conn.execute(text(f"DELETE FROM {table}"))
            for table in SEED_TABLE_ORDER:
                rows = data.get(table) or []
                if rows:
                    cols = list(rows[0].keys())
                    col_list = ", ".join(cols)
                    placeholders = ", ".join(f":{c}" for c in cols)
                    stmt = text(f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})")
                    conn.execute(stmt, rows)
                counts[table] = len(rows)
        finally:
            if is_mysql:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return counts


def _audit_hash(record_without_hash: dict[str, Any], prev_hash: str) -> str:
    canonical = json.dumps(record_without_hash, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev_hash + canonical).encode("utf-8")).hexdigest()


def append_tidb_audit(
    engine: Engine,
    *,
    run_id: str,
    user_id: str | None,
    agent: str,
    tool: str,
    resource: str,
    action: str,
    decision: str,
    reason: str,
    ts: str | None = None,
) -> dict[str, Any]:
    """Ghi 1 dòng audit append-only có hash-chain `sha256` vào bảng `audit_log` trên TiDB/SQL."""
    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    stamp = ts or datetime.now(UTC).isoformat(timespec="milliseconds")
    with engine.begin() as conn:
        lock_sql = (
            "SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1 FOR UPDATE"
            if is_mysql
            else ("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1")
        )
        row = conn.execute(text(lock_sql)).fetchone()
        prev_hash = str(row[0]) if row else GENESIS_HASH
        payload = {
            "ts": stamp,
            "run_id": run_id,
            "user_id": user_id,
            "agent": agent,
            "tool": tool,
            "resource": resource,
            "action": action,
            "decision": decision,
            "reason": reason,
            "prev_hash": prev_hash,
        }
        digest = _audit_hash(payload, prev_hash)
        record = {**payload, "hash": digest}
        conn.execute(
            text(
                "INSERT INTO audit_log "
                "(ts, run_id, user_id, agent, tool, resource, action, decision, reason, prev_hash, hash) "
                "VALUES (:ts, :run_id, :user_id, :agent, :tool, :resource, :action, :decision, "
                ":reason, :prev_hash, :hash)"
            ),
            record,
        )
    return record


def verify_tidb_audit(engine: Engine) -> dict[str, Any]:
    """Kiểm tra toàn vẹn chuỗi hash `sha256` trong bảng `audit_log`."""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT seq, ts, run_id, user_id, agent, tool, resource, action, decision, reason, prev_hash, hash "
                    "FROM audit_log ORDER BY seq ASC"
                )
            )
            .mappings()
            .all()
        )

    prev = GENESIS_HASH
    for idx, row in enumerate(rows, start=1):
        if row["prev_hash"] != prev:
            return {"ok": False, "lines": len(rows), "bad_line": idx, "error": "prev_hash_mismatch"}
        payload = {
            k: row[k]
            for k in (
                "ts",
                "run_id",
                "user_id",
                "agent",
                "tool",
                "resource",
                "action",
                "decision",
                "reason",
                "prev_hash",
            )
        }
        expected = _audit_hash(payload, prev)
        if row["hash"] != expected:
            return {"ok": False, "lines": len(rows), "bad_line": idx, "error": "hash_mismatch"}
        prev = str(row["hash"])
    return {"ok": True, "lines": len(rows), "bad_line": None, "error": None}


def ping_tidb(url: str | None = None) -> dict[str, Any]:
    """Kiểm tra kết nối sống tới TiDB Cloud."""
    engine = create_tidb_engine(url)
    try:
        with engine.connect() as conn:
            ver = conn.execute(text("SELECT VERSION()")).scalar()
            db = conn.execute(text("SELECT DATABASE()")).scalar()
        return {"ok": True, "version": str(ver), "database": str(db)}
    finally:
        engine.dispose()
