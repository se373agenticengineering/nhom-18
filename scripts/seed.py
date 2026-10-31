"""Đưa mọi hệ thống giả lập về trạng thái gốc trước mỗi lần chạy eval.

Hiện mới có HR (UC-03): dựng lại var/uc03/hr.db từ data/hr/. Các hệ thống ledger, inventory, crm
sẽ thêm vào đây khi UC tương ứng có fixture.
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

UC03_DIR = ROOT / "var" / "uc03"


def seed_hr() -> None:
    from opsagent.hr.repository import HRRepository

    shutil.rmtree(UC03_DIR, ignore_errors=True)
    HRRepository(UC03_DIR / "hr.db", ROOT / "data" / "hr").seed()


def main() -> None:
    seed_hr()
    print("seed: hr.db reset")


if __name__ == "__main__":
    main()
