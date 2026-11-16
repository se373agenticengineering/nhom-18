"""Kiểm metadata và cấu trúc các tài liệu trong data/kb/.

Chạy: python scripts/validate_kb.py [thư_mục_kb]
Thoát mã 1 nếu có lỗi.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from opsagent.rag.kb_validate import COMPANY_DIR, KB_DIR, validate  # noqa: E402

__all__ = ["COMPANY_DIR", "KB_DIR", "validate"]


def main() -> int:
    kb_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else KB_DIR
    errors = validate(kb_dir)
    for e in errors:
        print(f"LỖI {e}")
    if errors:
        return 1
    print(f"OK: {kb_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
