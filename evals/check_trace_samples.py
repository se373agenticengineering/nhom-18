"""Kiểm trace mẫu trong `traces/samples/` (issue #82, rubric HR-03).

Mỗi UC nộp cần ≥ 1 trace thành công: tệp JSONL đọc được, mọi dòng đủ trường bắt buộc, cùng một
`run_id`, và không có span `error`. Chạy từ thư mục gốc repo:

    python -m evals.check_trace_samples               # kiểm các UC đã có thư mục
    python -m evals.check_trace_samples --require-all # thiếu UC nào cũng thoát mã 1 (trước khi nộp)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SAMPLES_DIR = Path("traces/samples")
REQUIRED_UCS = ("UC-01", "UC-02", "UC-03", "UC-04", "UC-05", "UC-06", "UC-09", "UC-10", "UC-11")
REQUIRED_FIELDS = ("ts", "run_id", "span_id", "kind", "name")
NOT_TRACE = {"audit.jsonl"}  # audit log hash chain, khác schema span nên không kiểm như trace


def check_file(path: Path) -> tuple[bool, str]:
    """Trả (thành công, lý do). Thành công = đủ trường, một run_id, không có span lỗi."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return False, f"không đọc được: {e}"
    spans = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            span = json.loads(line)
        except json.JSONDecodeError:
            return False, f"dòng {n} không phải JSON"
        if not isinstance(span, dict):
            return False, f"dòng {n} không phải object"
        missing = [k for k in REQUIRED_FIELDS if not span.get(k)]
        if missing:
            return False, f"dòng {n} thiếu trường {', '.join(missing)}"
        spans.append(span)
    if not spans:
        return False, "tệp rỗng"
    if len({s["run_id"] for s in spans}) != 1:
        return False, "nhiều hơn một run_id"
    if any(s.get("kind") == "error" or s.get("error") for s in spans):
        return False, "có span lỗi (trace thất bại, không tính là trace thành công)"
    return True, f"{len(spans)} span"


def check_uc(uc: str, root: Path = SAMPLES_DIR) -> dict:
    """Kết quả một UC: `files` là {đường dẫn: (ok, lý do)}, `ok_count` là số trace thành công."""
    folder = root / uc
    files = {}
    if folder.is_dir():
        for path in sorted(folder.rglob("*.jsonl")):
            if path.name in NOT_TRACE:
                continue
            files[path.relative_to(root).as_posix()] = check_file(path)
    ok_count = sum(1 for ok, _ in files.values() if ok)
    return {"uc": uc, "exists": folder.is_dir(), "files": files, "ok_count": ok_count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--require-all", action="store_true", help="thiếu UC nào cũng thoát mã 1")
    parser.add_argument("--root", type=Path, default=SAMPLES_DIR)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # console Windows mặc định cp1252, không in được tiếng Việt
        sys.stdout.reconfigure(encoding="utf-8")

    bad = 0
    for uc in REQUIRED_UCS:
        r = check_uc(uc, args.root)
        if r["ok_count"]:
            print(f"OK       {uc}: {r['ok_count']}/{len(r['files'])} trace thành công")
        elif r["exists"]:
            print(f"KHÔNG ĐẠT {uc}: chưa có trace thành công")
            bad += 1
        else:
            print(f"THIẾU    {uc}: chưa có thư mục {args.root / uc}")
            bad += 1 if args.require_all else 0
        for name, (ok, why) in r["files"].items():
            if not ok:
                print(f"           không tính {name}: {why}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
