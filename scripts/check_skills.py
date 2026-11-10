"""Kiểm mỗi skills/*/SKILL.md theo format skill của nhóm.

    python scripts/check_skills.py [--strict] [thư mục skills]

Format gồm yêu cầu buổi 4 và một số quy ước riêng của nhóm:

Buổi 4
- `SKILL.md` dưới 200 dòng và dưới 16 000 ký tự (đếm sau khi chuẩn hoá Unicode NFC).
- Front matter: `name` ≤ 64 ký tự, `description` ≤ 1 024 ký tự; tổng `description` +
  `when_to_use` + `when_not_to_use` ≤ 2 048 ký tự.
- `when_to_use` và `when_not_to_use` đều bắt buộc.
- `## Steps` là danh sách đánh số 5–8 bước, bước cuối nhắc tới `Final check`.
- Có thư mục `references/` và `examples/` cạnh `SKILL.md`.

Quy ước nhóm (không có trong buổi 4)
- Front matter có `owner_department` thuộc danh sách phòng ban và `version` dạng x.y.z.
- 6 mục `##` theo thứ tự cố định: Inputs, Outputs, Steps, Constraints, Examples, Final check.
- `name` trùng tên thư mục. Chỉ dẫn trong file viết tiếng Anh (chuỗi gửi cho LLM).

Chỗ còn `TODO` (hoặc `tools: []`, mục trống) là skill khung: chỉ cảnh báo, và `--strict`
coi là lỗi. Thiếu thư mục `references/`, `examples/` cũng vậy.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

import yaml

REQUIRED_FIELDS = ("name", "version", "owner_department", "description", "when_to_use", "when_not_to_use", "tools")
REQUIRED_SECTIONS = ("Inputs", "Outputs", "Steps", "Constraints", "Examples", "Final check")
REQUIRED_DIRS = ("references", "examples")
DEPARTMENTS = ("hr", "finance", "ops", "sales", "marketing", "cs", "orchestrator")

MAX_LINES = 200  # dưới 200 dòng
MAX_CHARS = 16_000  # dưới 16 000 ký tự
MAX_NAME = 64
MAX_DESCRIPTION = 1_024
MAX_TRIGGER_TEXT = 2_048  # description + when_to_use + when_not_to_use
MIN_STEPS, MAX_STEPS = 5, 8

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
FRONT_MATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)
TODO_RE = re.compile(r"^\W*todo\b", re.IGNORECASE)  # "TODO", "todo: viết sau", "[TODO]"
STEP_RE = re.compile(r"^\d+\.\s+\S")  # chỉ bước ở cột 0, bỏ qua bước con thụt đầu dòng
HEADING_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def is_placeholder(value) -> bool:
    """Giá trị của skill khung: TODO, danh sách rỗng."""
    if isinstance(value, str):
        return bool(TODO_RE.match(value))
    return isinstance(value, list) and not value


def sections(body: str) -> tuple[list[str], dict[str, str]]:
    """(tên các mục `##` theo thứ tự, nội dung từng mục); `##` trong khối code không tính."""
    order: list[str] = []
    content: dict[str, list[str]] = {}
    current: str | None = None
    in_fence = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence and (m := HEADING_RE.match(line)):
            current = m.group(1).strip()
            order.append(current)
            content.setdefault(current, [])
            continue
        if current is not None:
            content[current].append(line)
    return order, {k: "\n".join(v) for k, v in content.items()}


def check_skill(path: Path, *, strict: bool = False) -> tuple[list[str], list[str]]:
    """Trả về (lỗi, cảnh báo) của một file SKILL.md."""
    errors: list[str] = []
    warnings: list[str] = []

    def placeholder(msg: str) -> None:
        (errors if strict else warnings).append(msg)

    text = unicodedata.normalize("NFC", path.read_text(encoding="utf-8-sig"))
    lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    if lines >= MAX_LINES:
        errors.append(f"file dài {lines} dòng, phải dưới {MAX_LINES}")
    if len(text) >= MAX_CHARS:
        errors.append(f"file dài {len(text)} ký tự, phải dưới {MAX_CHARS}")

    match = FRONT_MATTER_RE.match(text)
    if not match:
        return [*errors, "thiếu front matter YAML ở đầu file (--- ... ---)"], warnings
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        return [*errors, f"front matter không phải YAML hợp lệ: {exc}"], warnings
    if not isinstance(meta, dict):
        return [*errors, "front matter phải là một mapping"], warnings

    for field in REQUIRED_FIELDS:
        if field not in meta:
            errors.append(f"thiếu trường `{field}`")
        elif meta[field] is None or meta[field] == "":
            errors.append(f"trường `{field}` để trống")
        elif field != "tools" and not isinstance(meta[field], str):
            errors.append(
                f"trường `{field}` phải là chuỗi, đang là {meta[field]!r} (đặt trong dấu nháy nếu có `[`, `:`)"
            )
        elif is_placeholder(meta[field]):
            placeholder(f"trường `{field}` chưa điền ({meta[field]!r})")

    name = meta.get("name")
    if isinstance(name, str) and name:
        if name != path.parent.name:
            errors.append(f"`name` ({name}) phải trùng tên thư mục ({path.parent.name})")
        if len(name) > MAX_NAME:
            errors.append(f"`name` dài {len(name)} ký tự, tối đa {MAX_NAME}")
    version = meta.get("version")
    if version and not VERSION_RE.match(str(version)):
        errors.append(f"`version` phải dạng x.y.z, đang là {version!r}")
    dept = meta.get("owner_department")
    if dept and dept not in DEPARTMENTS:
        errors.append(f"`owner_department` {dept!r} không thuộc {', '.join(DEPARTMENTS)}")
    if "tools" in meta and meta["tools"] is not None and not isinstance(meta["tools"], list):
        errors.append("`tools` phải là danh sách")

    description = meta.get("description")
    if isinstance(description, str) and len(description) > MAX_DESCRIPTION:
        errors.append(f"`description` dài {len(description)} ký tự, tối đa {MAX_DESCRIPTION}")
    trigger = sum(
        len(meta[f]) for f in ("description", "when_to_use", "when_not_to_use") if isinstance(meta.get(f), str)
    )
    if trigger > MAX_TRIGGER_TEXT:
        errors.append(
            f"`description` + `when_to_use` + `when_not_to_use` dài {trigger} ký tự, tối đa {MAX_TRIGGER_TEXT}"
        )

    body = match.group(2)
    headings, by_name = sections(body)
    missing = [s for s in REQUIRED_SECTIONS if s not in headings]
    if missing:
        errors.append("thiếu mục: " + ", ".join(f"## {s}" for s in missing))
    elif [h for h in headings if h in REQUIRED_SECTIONS] != list(REQUIRED_SECTIONS):
        errors.append("các mục phải theo thứ tự: " + " → ".join(REQUIRED_SECTIONS))

    steps_body = by_name.get("Steps")
    if steps_body is not None:
        steps = [ln for ln in steps_body.splitlines() if STEP_RE.match(ln)]
        if not steps_body.strip() or is_placeholder(steps_body.strip()):
            placeholder("mục `## Steps` chưa viết")
        elif not MIN_STEPS <= len(steps) <= MAX_STEPS:
            errors.append(f"`## Steps` có {len(steps)} bước đánh số, phải {MIN_STEPS}–{MAX_STEPS}")
        elif "final check" not in steps[-1].lower():
            errors.append("bước cuối của `## Steps` phải nhắc tới `Final check`")

    for dirname in REQUIRED_DIRS:
        if not (path.parent / dirname).is_dir():
            placeholder(f"thiếu thư mục `{dirname}/`")
    return errors, warnings


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # console Windows mặc định cp1252
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("root", nargs="?", default="skills", help="thư mục chứa các skill (mặc định: skills)")
    parser.add_argument("--strict", action="store_true", help="coi TODO, tools rỗng, mục trống, thiếu thư mục là lỗi")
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
    print(f"\n{len(files) - failed}/{len(files)} skill đạt format")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
