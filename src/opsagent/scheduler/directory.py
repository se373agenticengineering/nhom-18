"""Danh bạ nhân viên cho UC-06: kiểm người nhận nội bộ và tra chức danh → user_id.

Nguồn mặc định là `data/company/employees.json` (hồ sơ công ty #108). Chỉ đọc; không có đường ghi.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = ROOT / "data" / "company" / "employees.json"


class Employee(BaseModel):
    employee_id: str
    name: str
    department: str
    role: str
    branch: str
    status: str = "active"


class Directory:
    def __init__(self, employees: Iterable[Employee]):
        self._by_id = {e.employee_id: e for e in employees}

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PATH) -> Directory:
        rows = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return cls(Employee(**{k: r[k] for k in Employee.model_fields if k in r}) for r in rows)

    def get(self, user_id: str) -> Employee | None:
        return self._by_id.get(user_id)

    def is_active(self, user_id: str) -> bool:
        e = self.get(user_id)
        return e is not None and e.status == "active"

    def find(self, *, role: str | None = None, department: str | None = None) -> list[Employee]:
        """Nhân viên đang làm việc theo vai trò và phòng ban (thiếu tiêu chí nào thì không lọc theo đó)."""
        return [
            e
            for e in self._by_id.values()
            if e.status == "active"
            and (role is None or e.role == role)
            and (department is None or e.department == department)
        ]
