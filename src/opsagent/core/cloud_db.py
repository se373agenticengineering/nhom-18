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
import sqlite3
import ssl
from contextlib import closing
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
    "stock_transfer_events": """
        CREATE TABLE IF NOT EXISTS stock_transfer_events (
            event_id VARCHAR(191) PRIMARY KEY,
            request_id VARCHAR(191) NOT NULL,
            action VARCHAR(64) NOT NULL,
            user_id VARCHAR(191) NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            payload_json LONGTEXT NOT NULL
        )
    """,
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
            idempotency_key VARCHAR(191) PRIMARY KEY,
            run_id VARCHAR(191) NOT NULL,
            job_id VARCHAR(191) NOT NULL,
            period VARCHAR(64) NOT NULL,
            status VARCHAR(64) NOT NULL,
            lease_until VARCHAR(64),
            sections_done LONGTEXT NOT NULL,
            scheduled_for VARCHAR(64) NOT NULL,
            started_at VARCHAR(64) NOT NULL,
            finished_at VARCHAR(64),
            error LONGTEXT,
            UNIQUE KEY uq_job_runs_run_id (run_id)
        )
    """,
    "job_deliveries": """
        CREATE TABLE IF NOT EXISTS job_deliveries (
            dedupe_key VARCHAR(191) PRIMARY KEY,
            idempotency_key VARCHAR(191) NOT NULL,
            user_id VARCHAR(191) NOT NULL,
            status VARCHAR(64) NOT NULL
        )
    """,
    "uc03_hr_metadata": """
        CREATE TABLE IF NOT EXISTS uc03_hr_metadata (
            `key` VARCHAR(191) PRIMARY KEY,
            value LONGTEXT NOT NULL
        )
    """,
    "uc03_hr_employees": """
        CREATE TABLE IF NOT EXISTS uc03_hr_employees (
            employee_id VARCHAR(191) PRIMARY KEY,
            payload LONGTEXT NOT NULL
        )
    """,
    "uc03_hr_balances": """
        CREATE TABLE IF NOT EXISTS uc03_hr_balances (
            employee_id VARCHAR(191) NOT NULL,
            year BIGINT NOT NULL,
            annual_days VARCHAR(64) NOT NULL,
            version BIGINT NOT NULL DEFAULT 1,
            PRIMARY KEY (employee_id, year)
        )
    """,
    "uc03_hr_shifts": """
        CREATE TABLE IF NOT EXISTS uc03_hr_shifts (
            shift_id VARCHAR(191) PRIMARY KEY,
            employee_id VARCHAR(191),
            branch VARCHAR(64),
            work_date VARCHAR(64),
            payload LONGTEXT NOT NULL
        )
    """,
    "uc03_hr_attendance": """
        CREATE TABLE IF NOT EXISTS uc03_hr_attendance (
            attendance_id VARCHAR(191) PRIMARY KEY,
            employee_id VARCHAR(191),
            branch VARCHAR(64),
            work_date VARCHAR(64),
            payload LONGTEXT NOT NULL
        )
    """,
    "uc03_hr_approvals": """
        CREATE TABLE IF NOT EXISTS uc03_hr_approvals (
            approval_id VARCHAR(191) PRIMARY KEY,
            run_id VARCHAR(191) NOT NULL,
            requested_by VARCHAR(191) NOT NULL,
            approver_user_id VARCHAR(191) NOT NULL,
            status VARCHAR(64) NOT NULL,
            payload LONGTEXT NOT NULL,
            payload_hash VARCHAR(128) NOT NULL,
            created_at VARCHAR(64) NOT NULL,
            decided_at VARCHAR(64),
            decision_note LONGTEXT,
            expires_at VARCHAR(64) NOT NULL,
            UNIQUE KEY uq_uc03_hr_approvals_run (run_id)
        )
    """,
    "uc03_hr_leave_updates": """
        CREATE TABLE IF NOT EXISTS uc03_hr_leave_updates (
            record_id VARCHAR(191) PRIMARY KEY,
            approval_id VARCHAR(191) NOT NULL,
            request_id VARCHAR(191) NOT NULL,
            employee_id VARCHAR(191) NOT NULL,
            applied_at VARCHAR(64) NOT NULL,
            UNIQUE KEY uq_uc03_hr_leave_approval (approval_id),
            UNIQUE KEY uq_uc03_hr_leave_request (request_id)
        )
    """,
    "audit_log": """
        CREATE TABLE IF NOT EXISTS audit_log (
            seq BIGINT AUTO_INCREMENT PRIMARY KEY,
            ts VARCHAR(64) NOT NULL,
            run_id VARCHAR(191) NOT NULL,
            user_id VARCHAR(191),
            agent VARCHAR(64),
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
    # Bỏ inline `REFERENCES tbl(col)` trong định nghĩa cột vì TiDB/MySQL yêu cầu cú pháp FOREIGN KEY chuẩn,
    # nhưng giữ nguyên mệnh đề `FOREIGN KEY (col) REFERENCES tbl(col)` ở cấp bảng.
    sql = re.sub(
        r"(FOREIGN\s+KEY\s*\([^)]+\)\s+REFERENCES\s+[A-Za-z0-9_]+\s*\([^)]+\))|\s+REFERENCES\s+[A-Za-z0-9_]+\s*\([^)]+\)",
        lambda m: m.group(1) or "",
        sql,
        flags=re.I,
    )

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


_UPGRADE_REQUIRED_COL = {"job_runs": "idempotency_key", "job_deliveries": "dedupe_key"}


def _upgrade_empty_legacy_tables(conn: Any) -> None:
    """Nếu `job_runs`/`job_deliveries` rỗng mang schema cũ, xoá để tạo lại đúng chuẩn `scheduler/runs.py`."""
    for tbl, required_col in _UPGRADE_REQUIRED_COL.items():
        has_tbl = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :tbl"
            ),
            {"tbl": tbl},
        ).scalar()
        if not has_tbl:
            continue
        has_col = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :tbl AND COLUMN_NAME = :col"
            ),
            {"tbl": tbl, "col": required_col},
        ).scalar()
        if not has_col:
            row_cnt = conn.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar() or 0
            if row_cnt == 0:
                conn.execute(text(f"DROP TABLE {tbl}"))
    is_nullable = conn.execute(
        text(
            "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'audit_log' AND COLUMN_NAME = 'agent'"
        )
    ).scalar()
    if is_nullable == "NO":
        conn.execute(text("ALTER TABLE audit_log MODIFY COLUMN agent VARCHAR(64) NULL"))


def ensure_tidb_schema(engine: Engine) -> list[str]:
    """Tạo đầy đủ 22 bảng dữ liệu công ty và các bảng scheduler/UC-03/audit trên TiDB (hoặc SQLite test)."""
    from scripts.company_schema import SCHEMA

    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    created: list[str] = []
    with engine.begin() as conn:
        if is_mysql:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
            _upgrade_empty_legacy_tables(conn)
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

            # Nâng cấp bảng chuyển hàng có sẵn; schema mới tự chứa các cột này.
            from sqlalchemy import inspect

            from opsagent.stock_transfers import COLUMNS

            existing_columns = {c["name"] for c in inspect(conn).get_columns("stock_requests")}
            for name, ddl in COLUMNS.items():
                if name not in existing_columns:
                    cloud_ddl = ddl.replace("TEXT", "VARCHAR(191)").replace("INTEGER", "BIGINT") if is_mysql else ddl
                    conn.execute(text(f"ALTER TABLE stock_requests ADD COLUMN {name} {cloud_ddl}"))

            for table, mysql_ddl in EXTRA_CLOUD_TABLES.items():
                if is_mysql:
                    conn.execute(text(mysql_ddl))
                else:
                    sqlite_stmt = (
                        mysql_ddl.replace("BIGINT AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
                        .replace("LONGTEXT", "TEXT")
                        .replace("`", '"')
                    )
                    sqlite_stmt = re.sub(r",?\s*\bINDEX\s+\w+\s*\([^)]+\)", "", sqlite_stmt)
                    sqlite_stmt = re.sub(r",\s*UNIQUE\s+KEY\s+\w+\s*(\([^)]+\))", r", UNIQUE \1", sqlite_stmt)
                    conn.execute(text(sqlite_stmt))
                created.append(table)
        finally:
            if is_mysql:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return created


def _insert_rows(conn: Any, preparer: Any, table: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    cols = list(rows[0].keys())
    col_list = ", ".join(preparer.quote(c) for c in cols)
    placeholders = ", ".join(f":{c}" for c in cols)
    stmt = text(f"INSERT INTO {preparer.quote(table)} ({col_list}) VALUES ({placeholders})")
    conn.execute(stmt, rows)
    return len(rows)


def seed_company_to_tidb(engine: Engine, source: Path | str | None = None) -> dict[str, int]:
    """Nạp tái lập toàn bộ dữ liệu công ty hư cấu từ `data/company/` lên TiDB Cloud."""
    from scripts.seed import load_data

    src_dir = Path(source or ROOT / "data" / "company")
    data = load_data(src_dir)
    ensure_tidb_schema(engine)

    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    preparer = engine.dialect.identifier_preparer
    counts: dict[str, int] = {}
    with engine.begin() as conn:
        if is_mysql:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for table in reversed(SEED_TABLE_ORDER):
                conn.execute(text(f"DELETE FROM {table}"))
            for table in SEED_TABLE_ORDER:
                counts[table] = _insert_rows(conn, preparer, table, data.get(table) or [])
        finally:
            if is_mysql:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return counts


def _read_sqlite_rows(db_path: Path, table: str) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    with closing(sqlite3.connect(db_path)) as sconn:
        sconn.row_factory = sqlite3.Row
        exists = sconn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            return []
        return [dict(r) for r in sconn.execute(f'SELECT * FROM "{table}"').fetchall()]


def migrate_runtime_to_tidb(
    engine: Engine,
    *,
    db_dir: Path | str | None = None,
    company_dir: Path | str | None = None,
    audit_file: Path | str | None = None,
) -> dict[str, int]:
    """Chuyển toàn bộ dữ liệu thực tế từ `var/*.db`, `var/scheduler.db`, `var/uc03/hr.db` và `audit.jsonl` lên TiDB."""
    from scripts.seed import load_data

    resolved_db = Path(db_dir or ROOT / "var")
    resolved_company = Path(company_dir or ROOT / "data" / "company")
    resolved_audit = Path(audit_file or ROOT / "audit" / "audit.jsonl")

    ensure_tidb_schema(engine)
    fallback_data = load_data(resolved_company) if resolved_company.is_dir() else {}

    # Bảng nguồn chuẩn cho 22 bảng nghiệp vụ (ưu tiên dữ liệu runtime trong var/*.db)
    runtime_sources: dict[str, Path] = {
        "approvals": resolved_db / "approvals.db",
        "customers": resolved_db / "crm.db",
        "orders": resolved_db / "crm.db",
        "company": resolved_db / "hr.db",
        "branches": resolved_db / "hr.db",
        "departments": resolved_db / "hr.db",
        "employees": resolved_db / "hr.db",
        "shifts": resolved_db / "hr.db",
        "attendance": resolved_db / "hr.db",
        "leave_balance": resolved_db / "hr.db",
        "leave_requests": resolved_db / "hr.db",
        "payroll": resolved_db / "hr.db",
        "items": resolved_db / "inventory.db",
        "stocks": resolved_db / "inventory.db",
        "stock_requests": resolved_db / "inventory.db",
        "stock_transfer_events": resolved_db / "inventory.db",
        "products": resolved_db / "inventory.db",
        "suppliers": resolved_db / "ledger.db",
        "purchase_orders": resolved_db / "ledger.db",
        "receipts": resolved_db / "ledger.db",
        "invoices": resolved_db / "ledger.db",
        "entries": resolved_db / "ledger.db",
        "payment_requests": resolved_db / "ledger.db",
    }

    scheduler_tables = ("scheduled_jobs", "confirmations", "job_runs", "job_deliveries")
    uc03_map = {
        "uc03_hr_metadata": "metadata",
        "uc03_hr_employees": "employees",
        "uc03_hr_balances": "balances",
        "uc03_hr_shifts": "shifts",
        "uc03_hr_attendance": "attendance",
        "uc03_hr_approvals": "approvals",
        "uc03_hr_leave_updates": "leave_updates",
    }

    audit_rows: list[dict[str, Any]] = []
    if resolved_audit.is_file():
        for raw_line in resolved_audit.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            rec = json.loads(raw_line)
            audit_rows.append(
                {
                    "ts": rec["ts"],
                    "run_id": rec["run_id"],
                    "user_id": rec.get("user_id"),
                    "agent": rec["agent"],
                    "tool": rec["tool"],
                    "resource": rec["resource"],
                    "action": rec["action"],
                    "decision": rec["decision"],
                    "reason": rec["reason"],
                    "prev_hash": rec["prev_hash"],
                    "hash": rec["hash"],
                }
            )

    is_mysql = engine.dialect.name in {"mysql", "mariadb"}
    preparer = engine.dialect.identifier_preparer
    counts: dict[str, int] = {}

    with engine.begin() as conn:
        if is_mysql:
            conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        try:
            for tbl in (*reversed(SEED_TABLE_ORDER), *scheduler_tables, *uc03_map):
                conn.execute(text(f"DELETE FROM {tbl}"))

            for tbl in SEED_TABLE_ORDER:
                src_db = runtime_sources[tbl]
                rows = _read_sqlite_rows(src_db, tbl) if src_db.is_file() else list(fallback_data.get(tbl) or [])
                counts[tbl] = _insert_rows(conn, preparer, tbl, rows)

            sched_db = resolved_db / "scheduler.db"
            for tbl in scheduler_tables:
                counts[tbl] = _insert_rows(conn, preparer, tbl, _read_sqlite_rows(sched_db, tbl))

            uc03_db = resolved_db / "uc03" / "hr.db"
            for cloud_tbl, local_tbl in uc03_map.items():
                counts[cloud_tbl] = _insert_rows(conn, preparer, cloud_tbl, _read_sqlite_rows(uc03_db, local_tbl))

            if audit_rows:
                conn.execute(text("DELETE FROM audit_log"))
                counts["audit_log"] = _insert_rows(conn, preparer, "audit_log", audit_rows)
        finally:
            if is_mysql:
                conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))

    if audit_rows:
        chain = verify_tidb_audit(engine)
        if not chain["ok"]:
            raise RuntimeError(f"Audit log hash-chain trên TiDB không hợp lệ sau khi chuyển: {chain}")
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
