"""Luật đọc tài liệu KB, cầu nối tạm cho tới khi UC-09 có `policy.check`.

UC-09 sở hữu luật này (spec UC-02 mục 2). Khi `config/policy.yaml` có luật đọc KB
thì `access_where` và `can_read` chuyển sang đọc từ đó, giữ nguyên chữ ký hàm.
"""

from __future__ import annotations

from typing import Protocol

OPEN_LEVELS = ["public", "internal"]


class Requester(Protocol):
    department: str
    role: str


def access_where(identity: Requester) -> dict | None:
    """Điều kiện `where` của Chroma giới hạn chunk người hỏi được đọc (QĐ-GEN-01 Điều 1).

    - Giám đốc và admin đọc mọi tài liệu (trả None, không lọc).
    - Trưởng phòng đọc thêm tài liệu `confidential` của chính phòng mình.
    - Còn lại chỉ đọc `public` và `internal`.
    """
    if identity.role in ("director", "admin"):
        return None
    if identity.role == "manager":
        return {
            "$or": [
                {"access_level": {"$in": OPEN_LEVELS}},
                {"$and": [{"access_level": "confidential"}, {"department": identity.department}]},
            ]
        }
    return {"access_level": {"$in": OPEN_LEVELS}}


def can_read(identity: Requester, access_level: str, department: str) -> bool:
    if identity.role in ("director", "admin") or access_level in OPEN_LEVELS:
        return True
    return identity.role == "manager" and department == identity.department
