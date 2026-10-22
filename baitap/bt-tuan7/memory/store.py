
"""SQLite memory store — nguồn dữ liệu chính của Challenge A.
Spec: docs/tasks/A-memory.md
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    topic          TEXT NOT NULL,
    key            TEXT NOT NULL,
    value          TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'active',
    superseded_by  INTEGER REFERENCES memories(id),
    reason         TEXT,
    source         TEXT NOT NULL,
    session_id     TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (status IN ('active', 'superseded'))
);

CREATE INDEX IF NOT EXISTS idx_mem_topic_key
ON memories(topic, key, status);

CREATE INDEX IF NOT EXISTS idx_mem_status
ON memories(status);

-- Mỗi topic/key chỉ được có một bản active.
CREATE UNIQUE INDEX IF NOT EXISTS idx_mem_one_active
ON memories(topic, key)
WHERE status = 'active';
"""


@dataclass
class MemoryItem:
    id: int
    topic: str
    key: str
    value: str
    status: str
    superseded_by: int | None
    reason: str | None
    source: str
    session_id: str | None
    created_at: str


class MemoryStore:
    def __init__(self, db_path: str | Path = "data/memory.db"):
        self.db_path = str(db_path)

        # Tạo thư mục cha nếu dùng database dạng file.
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        # Giữ một connection cho trường hợp database :memory:.
        # Các thao tác thông thường vẫn mở connection riêng.
        self._memory_keeper = None
        if self.db_path == ":memory:":
            self.db_path = ":memory:"

        conn = self._connect()
        try:
            conn.executescript(SCHEMA)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=30,
            uri=self.db_path.startswith("file:"),
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    @staticmethod
    def _normalize(topic: str, key: str, value: str) -> tuple[str, str, str]:
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError("topic must be a non-empty string")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("key must be a non-empty string")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("value must be a non-empty string")

        return topic.strip().lower(), key.strip().lower(), value.strip()

    @staticmethod
    def _to_item(row: sqlite3.Row | None) -> MemoryItem | None:
        if row is None:
            return None
        return MemoryItem(
            id=row["id"],
            topic=row["topic"],
            key=row["key"],
            value=row["value"],
            status=row["status"],
            superseded_by=row["superseded_by"],
            reason=row["reason"],
            source=row["source"],
            session_id=row["session_id"],
            created_at=row["created_at"],
        )

    def add(
        self,
        topic: str,
        key: str,
        value: str,
        source: str,
        session_id: str | None = None,
    ) -> MemoryItem:
        """Thêm memory, khử trùng hoặc thay thế bản active cũ."""
        topic, key, value = self._normalize(topic, key, value)
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")

            row = conn.execute(
                """
                SELECT * FROM memories
                WHERE topic = ? AND key = ? AND status = 'active'
                """,
                (topic, key),
            ).fetchone()

            # Ghi trùng: giữ nguyên bản ghi hiện có.
            if row is not None and row["value"] == value:
                item = self._to_item(row)
                conn.commit()
                assert item is not None
                return item

            # Giá trị khác: thay thế bản active hiện tại.
            if row is not None:
                item = self._supersede_in_transaction(
                    conn,
                    old_id=row["id"],
                    new_value=value,
                    reason="updated",
                    source=source.strip(),
                    session_id=session_id,
                )
                conn.commit()
                return item

            cursor = conn.execute(
                """
                INSERT INTO memories
                    (topic, key, value, status, source, session_id)
                VALUES (?, ?, ?, 'active', ?, ?)
                """,
                (topic, key, value, source.strip(), session_id),
            )
            new_id = cursor.lastrowid
            result = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (new_id,)
            ).fetchone()
            conn.commit()

            item = self._to_item(result)
            assert item is not None
            return item
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _supersede_in_transaction(
        self,
        conn: sqlite3.Connection,
        old_id: int,
        new_value: str,
        reason: str,
        source: str,
        session_id: str | None,
    ) -> MemoryItem:
        """Thay thế một bản active trong transaction đang mở."""
        old = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (old_id,)
        ).fetchone()

        if old is None:
            raise ValueError(f"memory #{old_id} does not exist")
        if old["status"] != "active":
            raise ValueError(f"memory #{old_id} is already superseded")

        if not isinstance(new_value, str) or not new_value.strip():
            raise ValueError("new_value must be a non-empty string")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be a non-empty string")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string")

        # Đổi trạng thái cũ trước để tuân thủ unique active index.
        conn.execute(
            """
            UPDATE memories
            SET status = 'superseded', reason = ?
            WHERE id = ? AND status = 'active'
            """,
            (reason.strip(), old_id),
        )

        cursor = conn.execute(
            """
            INSERT INTO memories
                (topic, key, value, status, source, session_id)
            VALUES (?, ?, ?, 'active', ?, ?)
            """,
            (
                old["topic"],
                old["key"],
                new_value.strip(),
                source.strip(),
                session_id,
            ),
        )
        new_id = cursor.lastrowid

        conn.execute(
            "UPDATE memories SET superseded_by = ? WHERE id = ?",
            (new_id, old_id),
        )

        row = conn.execute(
            "SELECT * FROM memories WHERE id = ?", (new_id,)
        ).fetchone()
        item = self._to_item(row)
        assert item is not None
        return item

    def supersede(
        self,
        old_id: int,
        new_value: str,
        reason: str,
        source: str,
        session_id: str | None = None,
    ) -> MemoryItem:
        """Tạo bản active mới và giữ bản cũ trong lịch sử."""
        if not isinstance(old_id, int) or isinstance(old_id, bool):
            raise ValueError("old_id must be an integer")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            item = self._supersede_in_transaction(
                conn,
                old_id=old_id,
                new_value=new_value,
                reason=reason,
                source=source,
                session_id=session_id,
            )
            conn.commit()
            return item
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get(self, id: int) -> MemoryItem | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (id,)
            ).fetchone()
            return self._to_item(row)
        finally:
            conn.close()

    def active(self, topic: str | None = None) -> list[MemoryItem]:
        conn = self._connect()
        try:
            if topic is None:
                rows = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE status = 'active'
                    ORDER BY topic, key, id
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE status = 'active' AND topic = ?
                    ORDER BY key, id
                    """,
                    (topic.strip().lower(),),
                ).fetchall()
            return [self._to_item(row) for row in rows]  # type: ignore[misc]
        finally:
            conn.close()

    def search(
        self, query: str, include_superseded: bool = False
    ) -> list[MemoryItem]:
        query = query.strip()
        if not query:
            return []

        conn = self._connect()
        try:
            status_clause = "" if include_superseded else "AND status = 'active'"
            rows = conn.execute(
                f"""
                SELECT * FROM memories
                WHERE (
                    topic LIKE ? OR key LIKE ? OR value LIKE ?
                )
                {status_clause}
                ORDER BY topic, key, id
                """,
                (f"%{query}%", f"%{query}%", f"%{query}%"),
            ).fetchall()
            return [self._to_item(row) for row in rows]  # type: ignore[misc]
        finally:
            conn.close()

    def history(self, topic: str, key: str) -> list[MemoryItem]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM memories
                WHERE topic = ? AND key = ?
                ORDER BY id ASC
                """,
                (topic.strip().lower(), key.strip().lower()),
            ).fetchall()
            return [self._to_item(row) for row in rows]  # type: ignore[misc]
        finally:
            conn.close()

    def topics(self) -> list[str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT DISTINCT topic FROM memories ORDER BY topic"
            ).fetchall()
            return [row["topic"] for row in rows]
        finally:
            conn.close()
