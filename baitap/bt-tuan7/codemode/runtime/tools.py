"""Helper SDK có sẵn TRONG container: code của model gọi `import tools`.

Chỉ đọc dưới /data (thư mục log mount read-only). Tài liệu API này được đưa vào mô tả tool run_code
để model biết cách dùng.

Thư mục gốc lấy từ biến môi trường DATA_ROOT (mặc định /data) MỘT LẦN lúc import: code của model đổi
os.environ sau đó không đổi được ranh giới. Unit test đặt DATA_ROOT rồi importlib.reload(module).

Lưu ý: đây chỉ là tiện ích, KHÔNG phải ranh giới bảo mật. Code của model vẫn có thể gọi open()/os thẳng; ranh giới
thật là container (network none, read-only, user 1000, cap-drop ALL, log mount ro).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

DATA_ROOT = "/data"
_ROOT = Path(os.environ.get("DATA_ROOT", DATA_ROOT)).resolve()   # đọc một lần, không đọc lại mỗi lần gọi


def _root() -> Path:
    return _ROOT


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


class Hits(list):
    """Kết quả grep: list các dict; `.truncated` = True nếu dừng ở max_hits (còn khớp mà không trả về)."""
    truncated: bool = False


def grep(pattern: str, path_glob: str = "**/*.log", max_hits: int = 1000) -> Hits:
    """Regex trên từng dòng -> [{'file', 'line_no', 'line'}]. Chạm max_hits thì `.truncated` = True:
    đừng dùng len(grep(...)) để đếm, dùng count()."""
    rx = re.compile(pattern)
    root = _root()
    hits = Hits()
    for f in _files(path_glob):
        with f.open(encoding="utf-8", errors="replace") as fh:
            for no, line in enumerate(fh, 1):
                if rx.search(line):
                    if len(hits) >= max_hits:
                        hits.truncated = True
                        return hits
                    hits.append({"file": f.relative_to(root).as_posix(), "line_no": no, "line": line.rstrip("\n")})
    return hits


def count(pattern: str, path_glob: str = "**/*.log") -> int:
    """Số dòng khớp regex (đầy đủ, không giới hạn max_hits)."""
    rx = re.compile(pattern)
    n = 0
    for f in _files(path_glob):
        with f.open(encoding="utf-8", errors="replace") as fh:
            n += sum(1 for line in fh if rx.search(line))
    return n
