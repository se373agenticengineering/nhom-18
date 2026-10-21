"""Helper SDK có sẵn TRONG container: code của model gọi `import tools`.

Chỉ đọc dưới /data (thư mục log mount read-only). Tài liệu API này được đưa vào mô tả tool run_code
để model biết cách dùng.
"""
from __future__ import annotations

DATA_ROOT = "/data"


def list_files(pattern: str = "**/*") -> list[str]:
    """Đường dẫn tương đối dưới /data khớp glob."""
    raise NotImplementedError


def read_file(path: str) -> str:
    raise NotImplementedError


def grep(pattern: str, path_glob: str = "**/*.log", max_hits: int = 1000) -> list[dict]:
    """Regex trên từng dòng -> [{'file', 'line_no', 'line'}]."""
    raise NotImplementedError
