"""Helper SDK có sẵn TRONG container: code của model gọi `import tools`.

Chỉ đọc dưới /data (thư mục log mount read-only). Tài liệu API này được đưa vào mô tả tool run_code
để model biết cách dùng.

Thư mục gốc lấy từ biến môi trường DATA_ROOT (mặc định /data) để unit test chạy được ngoài container.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

DATA_ROOT = "/data"


def _root() -> Path:
    return Path(os.environ.get("DATA_ROOT", DATA_ROOT)).resolve()


def _resolve(path: str) -> Path:
    """Đường dẫn tuyệt đối đã chuẩn hóa, bảo đảm nằm dưới root (chặn `..`, symlink trỏ ra ngoài)."""
    root = _root()
    p = Path(path)
    if ".." in p.parts:
        raise PermissionError(f"đường dẫn không hợp lệ (có '..'): {path}")
    full = (p if p.is_absolute() else root / p).resolve()
    if full != root and root not in full.parents:
        raise PermissionError(f"chỉ được đọc dưới {root}: {path}")
    return full


def _files(pattern: str) -> list[Path]:
    if ".." in Path(pattern).parts or Path(pattern).is_absolute():
        raise PermissionError(f"glob không hợp lệ: {pattern}")
    root = _root()
    out = []
    for f in root.glob(pattern):
        try:
            if f.is_file() and (f.resolve() == root or root in f.resolve().parents):
                out.append(f)
        except OSError:
            continue
    return sorted(out)


def list_files(pattern: str = "**/*") -> list[str]:
    """Đường dẫn tương đối dưới /data khớp glob."""
    root = _root()
    return [f.relative_to(root).as_posix() for f in _files(pattern)]


def read_file(path: str) -> str:
    return _resolve(path).read_text(encoding="utf-8", errors="replace")


def grep(pattern: str, path_glob: str = "**/*.log", max_hits: int = 1000) -> list[dict]:
    """Regex trên từng dòng -> [{'file', 'line_no', 'line'}]."""
    rx = re.compile(pattern)
    root = _root()
    hits: list[dict] = []
    for f in _files(path_glob):
        with f.open(encoding="utf-8", errors="replace") as fh:
            for no, line in enumerate(fh, 1):
                if rx.search(line):
                    hits.append({"file": f.relative_to(root).as_posix(), "line_no": no, "line": line.rstrip("\n")})
                    if len(hits) >= max_hits:
                        return hits
    return hits
