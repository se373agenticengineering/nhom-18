"""Factory khởi tạo LangGraph Checkpointer: SQLite cục bộ hoặc Neon PostgreSQL.

- Mặc định dùng `SqliteSaver` (`var/*/checkpoints.db`) để mọi test và chạy cục bộ không cần mạng.
- Khi bật cloud (`OPSAGENT_USE_CLOUD_DB=1` + `NEON_DATABASE_URL`) hoặc truyền trực tiếp `postgres_url`,
  dùng `PostgresSaver` chính chủ (`langgraph-checkpoint-postgres` + `psycopg`).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver


def resolve_postgres_url(postgres_url: str | None = None) -> str:
    """Trả về URL PostgreSQL (Neon) khi được truyền trực tiếp hoặc khi bật `OPSAGENT_USE_CLOUD_DB=1`."""
    if postgres_url is not None:
        return postgres_url.strip()
    if os.getenv("OPSAGENT_USE_CLOUD_DB") == "1":
        return os.getenv("NEON_DATABASE_URL", "").strip()
    return ""


def open_checkpointer(
    sqlite_path: Path | str,
    *,
    postgres_url: str | None = None,
) -> tuple[Any, Any]:
    """Mở checkpointer LangGraph và trả về `(saver, connection)` (gọi `connection.close()` khi đóng)."""
    pg_url = resolve_postgres_url(postgres_url)
    if pg_url:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        # Neon Serverless ngắt kết nối rảnh sau vài phút; dùng ConnectionPool kèm check_connection
        # và TCP keepalive để tự mở lại kết nối mới thay vì văng OperationalError.
        pool = ConnectionPool(
            pg_url,
            min_size=1,
            max_size=4,
            max_idle=120.0,
            max_lifetime=240.0,
            check=ConnectionPool.check_connection,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 3,
            },
            open=True,
        )
        try:
            saver = PostgresSaver(pool)
            saver.setup()
            return saver, pool
        except Exception:
            pool.close()
            raise

    path = Path(sqlite_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    return SqliteSaver(conn), conn


def ping_neon_postgres(postgres_url: str | None = None) -> dict[str, Any]:
    """Kiểm tra kết nối và đảm bảo bảng checkpoint LangGraph tồn tại trên Neon PostgreSQL."""
    url = (postgres_url or os.getenv("NEON_DATABASE_URL", "")).strip()
    if not url:
        raise ValueError("Thiếu biến môi trường NEON_DATABASE_URL.")
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    with psycopg.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row) as conn:
        saver = PostgresSaver(conn)
        saver.setup()
        row = conn.execute("SELECT version() AS ver, pg_database_size(current_database()) AS bytes").fetchone()
        return {
            "ok": True,
            "version": str(row["ver"]).split(",")[0] if row else "unknown",
            "size_bytes": int(row["bytes"]) if row else 0,
        }


def migrate_sqlite_checkpoints_to_postgres(
    sqlite_paths: list[Path | str],
    *,
    postgres_url: str | None = None,
    reset_existing: bool = False,
) -> dict[str, int]:
    """Chuyển toàn bộ checkpoint + writes từ các file `SqliteSaver` lên Neon `PostgresSaver`."""
    url = (postgres_url or os.getenv("NEON_DATABASE_URL", "")).strip()
    if not url:
        raise ValueError("Thiếu biến môi trường NEON_DATABASE_URL.")

    from collections import defaultdict

    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row

    cp_count = 0
    write_count = 0
    threads: set[str] = set()

    with psycopg.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row) as pg_conn:
        pg_saver = PostgresSaver(pg_conn)
        pg_saver.setup()
        if reset_existing:
            pg_conn.execute("DELETE FROM checkpoint_writes")
            pg_conn.execute("DELETE FROM checkpoint_blobs")
            pg_conn.execute("DELETE FROM checkpoints")

        for raw_path in sqlite_paths:
            src_path = Path(raw_path)
            if not src_path.is_file():
                continue
            sconn = sqlite3.connect(src_path, check_same_thread=False)
            try:
                sqlite_saver = SqliteSaver(sconn)
                tuples = list(sqlite_saver.list(None))
                for tup in reversed(tuples):
                    thread_id = str(tup.config["configurable"]["thread_id"])
                    ns = str(tup.config["configurable"].get("checkpoint_ns", ""))
                    cfg: dict[str, Any] = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns}}
                    if tup.parent_config and tup.parent_config.get("configurable", {}).get("checkpoint_id"):
                        cfg["configurable"]["checkpoint_id"] = tup.parent_config["configurable"]["checkpoint_id"]
                    saved_cfg = pg_saver.put(
                        cfg,
                        tup.checkpoint,
                        tup.metadata or {},
                        tup.checkpoint.get("channel_versions", {}),
                    )
                    cp_count += 1
                    threads.add(thread_id)
                    if tup.pending_writes:
                        grouped: dict[str, list[tuple[str, Any]]] = defaultdict(list)
                        for task_id, channel, value in tup.pending_writes:
                            grouped[str(task_id)].append((str(channel), value))
                        for task_id, task_writes in grouped.items():
                            pg_saver.put_writes(saved_cfg, task_writes, task_id)
                            write_count += len(task_writes)
            finally:
                sconn.close()

    return {"checkpoints": cp_count, "writes": write_count, "threads": len(threads)}
