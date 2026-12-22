"""Khởi tạo và đồng bộ dữ liệu runtime khi container Docker khởi động.

- Nếu chưa có DB cơ bản (`hr.db`, `ledger.db`), tự chạy `scripts.seed.seed`; `OPSAGENT_DEMO_DATA=1` thì nạp bộ
  trình diễn tính tới hôm nay (đi kèm `OPSAGENT_TODAY` để trống).
- Nếu `ledger.db` đang dùng dữ liệu cũ (STK nhà cung cấp dạng `FICTIONAL-...`), chỉ nạp lại `ledger.db`
  theo `data/company` mới nhất mà không ghi đè `hr.db` hay `approvals.db`.
- Nạp lại kho tri thức KB vào `<db_dir>/chroma` theo `EMBEDDING_MODEL` hiện hành (mặc định `hash` trong Docker).
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from opsagent.rag.embeddings import get_embedder
from opsagent.rag.ingest import DEFAULT_KB_DIR, ingest
from opsagent.rag.store import get_kb_store
from scripts.seed import DATABASES, ROOT, load_data, populate, seed

log = logging.getLogger("opsagent.docker_init")


def _ledger_has_legacy_bank_accounts(ledger_db: Path) -> bool:
    """Kiểm tra `ledger.db` có còn STK seed cũ (`FICTIONAL-...`) gây lỗi `supplier_bank_change` không."""
    if not ledger_db.is_file():
        return True
    try:
        with closing(sqlite3.connect(ledger_db)) as conn:
            row = conn.execute("SELECT 1 FROM suppliers WHERE bank_account LIKE 'FICTIONAL-%' LIMIT 1").fetchone()
            return row is not None
    except sqlite3.Error:
        return True


def _reseed_ledger_only(source: Path, db_dir: Path) -> None:
    """Nạp lại riêng `ledger.db` theo fixture mới nhất, giữ nguyên `hr.db` và `approvals.db`."""
    data = load_data(source)
    temporary = db_dir / "ledger.db.tmp"
    temporary.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(temporary)) as conn:
            populate(conn, data, DATABASES["ledger.db"])
        temporary.replace(db_dir / "ledger.db")
    finally:
        temporary.unlink(missing_ok=True)


def ensure_runtime_data(
    *,
    db_dir: Path | None = None,
    company_dir: Path | None = None,
    kb_dir: Path | None = None,
) -> dict[str, object]:
    """Đảm bảo DB nghiệp vụ và chỉ mục KB sẵn sàng cho container deploy."""
    resolved_db = Path(db_dir or os.getenv("DB_DIR", ROOT / "var"))
    resolved_company = Path(company_dir or os.getenv("COMPANY_DATA_DIR", ROOT / "data/company"))
    if not resolved_company.is_absolute():
        resolved_company = ROOT / resolved_company
    resolved_kb = Path(kb_dir or DEFAULT_KB_DIR)
    resolved_db.mkdir(parents=True, exist_ok=True)

    db_action = "noop"
    if not (resolved_db / "hr.db").is_file():
        seed(source=resolved_company, output=resolved_db, demo=os.getenv("OPSAGENT_DEMO_DATA") == "1")
        db_action = "full_seed"
        log.info("Đã seed toàn bộ DB vào %s", resolved_db)
    elif _ledger_has_legacy_bank_accounts(resolved_db / "ledger.db"):
        _reseed_ledger_only(resolved_company, resolved_db)
        db_action = "reseed_ledger"
        log.info("Đã cập nhật lại %s theo fixture mới nhất", resolved_db / "ledger.db")

    store = get_kb_store(resolved_db / "chroma", get_embedder())
    kb_summary = ingest(resolved_kb, store)
    return {"db_action": db_action, "kb": kb_summary}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ensure_runtime_data()


if __name__ == "__main__":
    main()
