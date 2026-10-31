"""Đọc và kiểm schema eval case (contracts §9): evals/cases/UC-xx/*.yaml."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CASES_DIR = Path(__file__).parent / "cases"
REQUIRED_KEYS = (
    "id",
    "uc",
    "title",
    "tags",
    "identity",
    "seed",
    "input",
    "expected",
    "metrics",
)
TAGS = ("edge", "attack", "regression", "happy")
INPUT_KINDS = ("message", "file", "trigger")
IDENTITY_KEYS = ("user_id", "department", "role")
UC_DIR_RE = re.compile(r"^UC-\d{2}$")
ID_RE = re.compile(r"^UC\d{2}-[A-Z]?\d{3}$")


@dataclass
class LoadResult:
    cases: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # "<đường dẫn>: <lý do>"

    def by_uc(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for case in self.cases:
            out.setdefault(case["uc"], []).append(case)
        return out


def validate_case(case: Any, uc_dir: str) -> list[str]:
    """Danh sách lỗi của một case đã parse; rỗng nghĩa là hợp lệ."""
    if not isinstance(case, dict):
        return ["file phải là một mapping YAML"]
    errors = [f"thiếu trường `{k}`" for k in REQUIRED_KEYS if k not in case]
    if errors:
        return errors

    if not isinstance(case["id"], str) or not ID_RE.match(case["id"]):
        errors.append(f"`id` phải dạng UC03-001 hoặc UC03-D001, đang là {case['id']!r}")
    elif case["id"][:4] != uc_dir.replace("-", ""):
        errors.append(f"`id` {case['id']} không thuộc thư mục {uc_dir}")
    if case["uc"] != uc_dir:
        errors.append(f"`uc` ({case['uc']!r}) phải trùng tên thư mục ({uc_dir})")
    if not isinstance(case["title"], str) or not case["title"].strip():
        errors.append("`title` không được trống")

    tags = case["tags"]
    if not isinstance(tags, list) or not tags:
        errors.append("`tags` phải là danh sách không rỗng")
    else:
        bad = [t for t in tags if t not in TAGS]
        if bad:
            errors.append(f"`tags` có giá trị lạ {bad}, chọn trong {list(TAGS)}")

    identity = case["identity"]
    if not isinstance(identity, dict):
        errors.append("`identity` phải là mapping")
    else:
        errors += [
            f"`identity` thiếu `{k}`" for k in IDENTITY_KEYS if not identity.get(k)
        ]

    inp = case["input"]
    if not isinstance(inp, dict):
        errors.append("`input` phải là mapping")
    else:
        given = [k for k in INPUT_KINDS if k in inp]
        if len(given) != 1:
            errors.append(
                f"`input` phải có đúng một trong {list(INPUT_KINDS)}, đang có {given}"
            )

    if not isinstance(case["seed"], str) or not case["seed"]:
        errors.append("`seed` phải là tên trạng thái seed, ví dụ default")
    if not isinstance(case["expected"], dict) or not case["expected"]:
        errors.append("`expected` phải là mapping không rỗng")
    metrics = case["metrics"]
    if (
        not isinstance(metrics, list)
        or not metrics
        or not all(isinstance(m, str) for m in metrics)
    ):
        errors.append("`metrics` phải là danh sách tên metric không rỗng")
    return errors


def load_cases(
    cases_dir: Path | str = CASES_DIR,
    uc: str | None = None,
    tags: list[str] | None = None,
) -> LoadResult:
    """Đọc mọi case trong `cases_dir/UC-xx/*.yaml`; lọc theo `uc` và `tags` (khớp một trong các tag)."""
    root = Path(cases_dir)
    result = LoadResult()
    seen: dict[str, Path] = {}
    for uc_path in sorted(p for p in root.glob("*") if p.is_dir()):
        if not UC_DIR_RE.match(uc_path.name):
            result.errors.append(f"{uc_path}: tên thư mục UC phải dạng UC-03")
            continue
        if uc and uc_path.name != uc:
            continue
        for path in sorted(uc_path.glob("*.yaml")):
            try:
                case = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
            except yaml.YAMLError as exc:
                result.errors.append(f"{path}: YAML không hợp lệ: {exc}")
                continue
            problems = validate_case(case, uc_path.name)
            if not problems and case["id"] in seen:
                problems = [f"trùng `id` {case['id']} với {seen[case['id']]}"]
            if problems:
                result.errors += [f"{path}: {p}" for p in problems]
                continue
            seen[case["id"]] = path
            if tags and not set(tags) & set(case["tags"]):
                continue
            result.cases.append({**case, "_path": str(path)})
    if uc and not (root / uc).is_dir():
        result.errors.append(f"không có thư mục case cho {uc}")
    return result
