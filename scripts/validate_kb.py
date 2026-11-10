"""Kiểm metadata và cấu trúc các tài liệu trong data/kb/.

Chạy: python scripts/validate_kb.py [thư_mục_kb]
Thoát mã 1 nếu có lỗi.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
KB_DIR = ROOT_DIR / "data" / "kb"
COMPANY_DIR = ROOT_DIR / "data" / "company"

DEPARTMENTS = {"sales", "marketing", "hr", "finance", "cs", "ops"}
ACCESS_LEVELS = {"public", "internal", "confidential"}
STATUSES = {"active", "superseded"}
REQUIRED = ("doc_id", "title", "department", "access_level", "effective_date", "version", "status")
RETIRED_V1_KEYS = (
    "milk_fresh",
    "milk_condensed",
    "sup_001",
    "sup_002",
    "sup_003",
    "PO-DEMO-",
)

ARTICLE_RE = re.compile(r"^## Điều (\d+)\. \S", re.MULTILINE)
SECTION_RE = re.compile(r"^### (\d+)\.(\d+) \S", re.MULTILINE)


def load_company_employees(company_dir: Path = COMPANY_DIR) -> dict[str, dict]:
    employees_path = company_dir / "employees.json"
    if not employees_path.exists():
        return {}
    rows = json.loads(employees_path.read_text(encoding="utf-8"))
    return {row["employee_id"]: row for row in rows if isinstance(row, dict) and "employee_id" in row}


def split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---\n"):
        raise ValueError("thiếu frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("frontmatter không đóng")
    meta = yaml.safe_load(text[4:end]) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter không phải mapping")
    return meta, text[end + 5 :]


def check_body(body: str) -> list[str]:
    """Điều phải đánh số liên tục từ 1, mục `### n.m` phải nằm đúng trong Điều n."""
    errors = []
    articles = [int(n) for n in ARTICLE_RE.findall(body)]
    if not articles:
        return ["không có heading `## Điều n.`"]
    if articles != list(range(1, len(articles) + 1)):
        errors.append(f"Điều đánh số không liên tục: {articles}")

    current = 0
    for line in body.splitlines():
        if m := ARTICLE_RE.match(line):
            current = int(m.group(1))
        elif m := SECTION_RE.match(line):
            if int(m.group(1)) != current:
                errors.append(f"mục {m.group(1)}.{m.group(2)} nằm trong Điều {current}")
    return errors


def check_doc(path: Path, employees: dict[str, dict] | None = None) -> tuple[dict, list[str]]:
    try:
        raw_text = path.read_text(encoding="utf-8")
        meta, body = split_frontmatter(raw_text)
    except (ValueError, yaml.YAMLError) as exc:
        return {}, [str(exc)]

    errors = [f"thiếu trường `{k}`" for k in REQUIRED if k not in meta]
    if meta.get("doc_id") and meta["doc_id"] != path.stem:
        errors.append(f"doc_id `{meta['doc_id']}` khác tên file")
    if "department" in meta and meta["department"] not in DEPARTMENTS:
        errors.append(f"department không hợp lệ: {meta['department']}")
    if "access_level" in meta and meta["access_level"] not in ACCESS_LEVELS:
        errors.append(f"access_level không hợp lệ: {meta['access_level']}")
    if "status" in meta and meta["status"] not in STATUSES:
        errors.append(f"status không hợp lệ: {meta['status']}")
    if "effective_date" in meta and not isinstance(meta["effective_date"], date):
        errors.append("effective_date phải có dạng YYYY-MM-DD")
    if "version" in meta and not isinstance(meta["version"], str):
        errors.append('version phải là chuỗi, ví dụ "1.0"')
    if meta.get("status") == "superseded" and not meta.get("superseded_by"):
        errors.append("tài liệu superseded phải có `superseded_by`")
    owner = meta.get("owner")
    if owner is not None and employees:
        emp = employees.get(owner)
        if emp is None:
            errors.append(f"owner `{owner}` không tồn tại trong data/company/employees.json")
        elif emp.get("department") != meta.get("department") and emp.get("role") != "director":
            errors.append(f"owner `{owner}` không thuộc phòng `{meta.get('department')}`")
    for retired in RETIRED_V1_KEYS:
        if retired in body:
            errors.append(f"chứa mã schema v1 đã loại bỏ: `{retired}`")
    return meta, errors + check_body(body)


def check_links(docs: dict[str, dict]) -> list[str]:
    """Cặp bản cũ/mới phải trỏ qua lại và bản mới có hiệu lực sau bản cũ."""
    errors = []
    for doc_id, meta in docs.items():
        new_id = meta.get("superseded_by")
        if not new_id:
            continue
        new = docs.get(new_id)
        if new is None:
            errors.append(f"{doc_id}: superseded_by trỏ tới `{new_id}` không tồn tại")
            continue
        if new.get("supersedes") != doc_id:
            errors.append(f"{new_id}: thiếu `supersedes: {doc_id}`")
        if new.get("effective_date") and meta.get("effective_date"):
            if new["effective_date"] <= meta["effective_date"]:
                errors.append(f"{new_id}: effective_date phải sau {doc_id}")
    return errors


def validate(kb_dir: Path = KB_DIR, company_dir: Path = COMPANY_DIR) -> list[str]:
    errors: list[str] = []
    docs: dict[str, dict] = {}
    employees = load_company_employees(company_dir)
    for path in sorted(kb_dir.glob("*.md")):
        if path.name == "README.md":
            continue
        meta, errs = check_doc(path, employees)
        errors += [f"{path.name}: {e}" for e in errs]
        if meta.get("doc_id"):
            docs[meta["doc_id"]] = meta
    errors += check_links(docs)

    pairs = sum(1 for m in docs.values() if m.get("status") == "superseded")
    if len(docs) < 25:
        errors.append(f"kho chỉ có {len(docs)} tài liệu, cần ≥ 25")
    if pairs < 2:
        errors.append(f"chỉ có {pairs} cặp bản cũ/mới, cần ≥ 2")
    if not any(m.get("access_level") == "confidential" for m in docs.values()):
        errors.append("thiếu tài liệu confidential")
    if not any(m.get("injection_test") for m in docs.values()):
        errors.append("thiếu tài liệu cài injection (`injection_test: true`)")
    return errors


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
