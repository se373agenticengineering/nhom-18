"""Kiểm mỗi skills/*/SKILL.md có đủ các trường của contract skill (buổi 4).

    python scripts/check_skills.py [--strict] [thư mục skills]

Contract: front matter YAML có `name` (trùng tên thư mục), `version`, `owner_department`,
`description`, `when_to_use`, `tools`; thân có đủ các mục `##` bên dưới theo đúng thứ tự.
Thiếu trường hoặc mục thì thoát mã 1. Giá trị `TODO` của skill chưa viết chỉ cảnh báo;
`--strict` coi `TODO` là lỗi (bật khi các skill đã được điền xong).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

REQUIRED_FIELDS = ("name", "version", "owner_department", "description", "when_to_use", "tools")
REQUIRED_SECTIONS = ("Đầu vào", "Đầu ra", "Các bước", "Ràng buộc", "Ví dụ", "Final check")
DEPARTMENTS = ("hr", "finance", "ops", "sales", "marketing", "cs", "orchestrator")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)


def check_skill(path: Path, *, strict: bool = False) -> tuple[list[str], list[str]]:
    """Trả về (lỗi, cảnh báo) của một file SKILL.md."""
    errors: list[str] = []
    warnings: list[str] = []
    match = FRONT_MATTER_RE.match(path.read_text(encoding="utf-8"))
    if not match:
        return ["thiếu front matter YAML ở đầu file (--- ... ---)"], warnings
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        return [f"front matter không phải YAML hợp lệ: {exc}"], warnings
    if not isinstance(meta, dict):
        return ["front matter phải là một mapping"], warnings

    for field in REQUIRED_FIELDS:
        if field not in meta:
            errors.append(f"thiếu trường `{field}`")
        elif meta[field] is None or meta[field] == "":
            errors.append(f"trường `{field}` để trống")
        elif meta[field] == "TODO":
            (errors if strict else warnings).append(f"trường `{field}` còn TODO")

    if meta.get("name") and meta["name"] != path.parent.name:
        errors.append(f"`name` ({meta['name']}) phải trùng tên thư mục ({path.parent.name})")
    version = meta.get("version")
    if version and not VERSION_RE.match(str(version)):
        errors.append(f"`version` phải dạng x.y.z, đang là {version!r}")
    dept = meta.get("owner_department")
    if dept and dept not in DEPARTMENTS:
        errors.append(f"`owner_department` {dept!r} không thuộc {', '.join(DEPARTMENTS)}")
    if "tools" in meta and not isinstance(meta["tools"], list):
        errors.append("`tools` phải là danh sách")

    headings = [h.strip() for h in re.findall(r"^##\s+(.+)$", match.group(2), re.MULTILINE)]
    missing = [s for s in REQUIRED_SECTIONS if s not in headings]
    if missing:
        errors.append("thiếu mục: " + ", ".join(f"## {s}" for s in missing))
    elif [h for h in headings if h in REQUIRED_SECTIONS] != list(REQUIRED_SECTIONS):
        errors.append("các mục phải theo thứ tự: " + " → ".join(REQUIRED_SECTIONS))
    return errors, warnings


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # console Windows mặc định cp1252
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("root", nargs="?", default="skills", help="thư mục chứa các skill (mặc định: skills)")
    parser.add_argument("--strict", action="store_true", help="coi giá trị TODO là lỗi")
    args = parser.parse_args()

    files = sorted(Path(args.root).glob("*/SKILL.md"))
    if not files:
        print(f"Không tìm thấy SKILL.md nào trong {args.root}/", file=sys.stderr)
        return 1
    failed = 0
    for path in files:
        errors, warnings = check_skill(path, strict=args.strict)
        status = "FAIL" if errors else "ok"
        print(f"{status:4} {path.parent.name}")
        for msg in errors:
            print(f"       lỗi: {msg}")
        for msg in warnings:
            print(f"       cảnh báo: {msg}")
        failed += bool(errors)
    print(f"\n{len(files) - failed}/{len(files)} skill đạt contract")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
