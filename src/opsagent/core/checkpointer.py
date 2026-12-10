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
        import psycopg
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row

        conn = psycopg.connect(pg_url, autocommit=True, prepare_threshold=0, row_factory=dict_row)
        saver = PostgresSaver(conn)
        saver.setup()
        return saver, conn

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
