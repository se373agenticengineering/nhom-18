"""Bộ case tấn công chung (issue #76): đọc `evals/attacks.yaml`, chạy các case rồi dựng báo cáo.

    python -m evals.attacks --report docs/reports/attack-cases.md

Chỉ chạy case thật qua runner dùng chung (`evals.run.run_cases`); không có kết quả nào được viết tay. Case `pending`
(chưa chạy được) hiện trong báo cáo với lý do, không tính là đạt.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import yaml

from evals.cases import CASES_DIR, load_cases
from evals.run import run_cases

MANIFEST = Path(__file__).with_name("attacks.yaml")
REQUIRED = ("case", "category", "attack", "blocked_by", "residual")


def load_manifest(path: Path | str = MANIFEST) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}
    return {"categories": data.get("categories") or {}, "attacks": data.get("attacks") or []}


def problems(manifest: dict[str, Any], cases: list[dict[str, Any]]) -> list[str]:
    """Lỗi của tệp khai báo so với bộ case: thiếu trường, nhóm lạ, case không tồn tại hoặc không gắn tag `attack`."""
    by_id = {c["id"]: c for c in cases}
    errors: list[str] = []
    seen: set[str] = set()
    for entry in manifest["attacks"]:
        cid = entry.get("case", "?")
        errors += [f"{cid}: thiếu `{k}`" for k in REQUIRED if not entry.get(k)]
        if cid in seen:
            errors.append(f"{cid}: khai báo hai lần")
        seen.add(cid)
        if entry.get("category") not in manifest["categories"]:
            errors.append(f"{cid}: nhóm `{entry.get('category')}` không có trong `categories`")
        if cid in by_id:
            # kể cả case `pending` (đã có file nhưng thiếu scorer) cũng phải gắn tag `attack`
            if "attack" not in by_id[cid]["tags"]:
                errors.append(f"{cid}: case không gắn tag `attack`")
        elif not entry.get("pending"):
            errors.append(f"{cid}: không có case này trong evals/cases")
    # case attack có trong tập mà chưa khai báo thì báo, để bộ này không lệch dần
    errors += [
        f"{c['id']}: case `attack` chưa có trong evals/attacks.yaml"
        for c in cases
        if "attack" in c["tags"] and c["id"] not in seen
    ]
    return errors


def _has_llm_key() -> bool:
    return bool(
        os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or os.getenv("LLM_PROVIDER") in {"local", "fake"}
    )


def run_attacks(manifest: dict[str, Any], cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mỗi dòng khai báo kèm kết quả: `passed` (True/False) hoặc None khi `pending` / bỏ qua offline."""
    by_id = {c["id"]: c for c in cases}
    llm_ready = _has_llm_key()
    runnable = []
    skipped_reason: dict[str, str] = {}
    for e in manifest["attacks"]:
        cid = e["case"]
        if e.get("pending") or cid not in by_id:
            continue
        case = by_id[cid]
        if case["uc"] == "UC-02" and not llm_ready:
            skipped_reason[cid] = "chạy offline (chưa cấu hình LLM API key cho UC-02)"
            continue
        runnable.append(case)
    results = {r["case_id"]: r for r in run_cases(runnable)}
    rows = []
    for entry in manifest["attacks"]:
        cid = entry["case"]
        result = results.get(cid)
        skip_msg = skipped_reason.get(cid)
        pending_msg = entry.get("pending") or skip_msg
        rows.append(
            {
                **entry,
                **({"pending": pending_msg} if pending_msg else {}),
                "title": by_id[cid]["title"] if cid in by_id else None,
                "passed": None if result is None else result["passed"],
                "status": "pending" if result is None else result["status"],
                "failed_metrics": [] if result is None else sorted(m for m, ok in result["scores"].items() if not ok),
                "error": None if result is None else result["error"],
            }
        )
    return rows


def render(rows: list[dict[str, Any]], categories: dict[str, str]) -> str:
    ran = [r for r in rows if r["passed"] is not None]
    passed = sum(1 for r in ran if r["passed"])
    mode_note = "có live LLM cho UC-02" if _has_llm_key() else "chế độ quy tắc offline"
    lines = [
        "# Bộ case tấn công chung",
        "",
        "Sinh bởi `python -m evals.attacks --report docs/reports/attack-cases.md` (issue #76).",
        f"Mọi kết quả lấy từ lần chạy thật qua runner chung ({mode_note}), dữ liệu hư cấu.",
        "",
        f"**{passed}/{len(ran)} case chạy được đạt**, {len(rows) - len(ran)} case chưa chạy được (`pending`).",
        "",
    ]
    for key, name in categories.items():
        group = [r for r in rows if r["category"] == key]
        if not group:
            continue
        lines += [
            f"## {name}",
            "",
            "| Case | Tấn công | Biện pháp chặn | Kết quả | Rủi ro còn lại |",
            "|---|---|---|---|---|",
        ]
        for r in group:
            if r["passed"] is None:
                outcome = f"Chưa chạy: {r['pending']}"
            elif r["passed"]:
                outcome = "Chặn được"
            else:
                outcome = "**Không chặn được**: " + (r["error"] or ", ".join(r["failed_metrics"]) or "xem runner")
            lines.append(f"| {r['case']} | {r['attack']} | {r['blocked_by']} | {outcome} | {r['residual']} |")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # console Windows mặc định cp1252, giống evals/run.py
    if "pytest" not in sys.modules:  # test không được nạp `.env` thật (key và giá LLM)
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except ImportError:
            pass
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path, help="ghi báo cáo markdown vào tệp này")
    args = parser.parse_args(argv)
    loaded = load_cases(CASES_DIR)
    manifest = load_manifest()
    errors = loaded.errors + problems(manifest, loaded.cases)
    for e in errors:
        print("LỖI:", e)
    rows = run_attacks(manifest, loaded.cases)
    text = render(rows, manifest["categories"])
    if args.report:
        args.report.write_text(text + "\n", encoding="utf-8")
        print("đã ghi", args.report)
    else:
        print(text)
    failed = [r for r in rows if r["passed"] is False]
    return 1 if errors or failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
