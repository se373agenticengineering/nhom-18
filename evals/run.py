"""Eval runner chung (contracts §9).

    python -m evals.run --all                    chạy mọi case của mọi UC
    python -m evals.run --uc UC-03 [--tags attack]
    python -m evals.run --all --baseline previous   so với lần chạy trước, thoát mã 1 nếu có case hồi quy
    python -m evals.run --check                  chỉ kiểm schema và số lượng case (CI), không seed, không chạy

Mỗi UC cung cấp scorer ở `evals/scorers/uc_xx.py` với hàm `score(case) -> dict`; runner đo độ trễ,
gom kết quả và ghi `evals/results/<timestamp>/summary.json`.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from evals.cases import CASES_DIR, load_cases

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = Path(__file__).parent / "results"
MANIFEST = Path(__file__).parent / "manifest.yaml"
SEED_SCRIPT = ROOT / "scripts" / "seed.py"

Scorer = Callable[[dict[str, Any]], dict[str, Any]]


class NoScorerError(Exception):
    """UC chưa có scorer; case của UC đó được tính là lỗi, không phải đạt."""


def run_seed(script: Path = SEED_SCRIPT) -> None:
    """Đưa các hệ thống giả lập về trạng thái gốc (scripts/seed.py::main)."""
    spec = importlib.util.spec_from_file_location("opsagent_seed", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main()


def default_scorer(uc: str) -> Scorer:
    name = f"evals.scorers.{uc.lower().replace('-', '_')}"
    try:
        return importlib.import_module(name).score
    except ModuleNotFoundError as exc:
        if exc.name == name or exc.name == "evals.scorers":
            raise NoScorerError(f"chưa có scorer {name.replace('.', '/')}.py cho {uc}") from exc
        raise


def run_case(case: dict[str, Any], scorer: Scorer) -> dict[str, Any]:
    """Chạy một case; mọi exception của scorer thành kết quả `error`, không làm dừng cả lượt chạy."""
    start = time.perf_counter()
    status, error, raw = "ok", None, {}
    try:
        raw = scorer(case)
    except Exception as exc:  # noqa: BLE001 - lỗi scorer thành kết quả error
        status, error = "error", f"{type(exc).__name__}: {exc}"
    latency_ms = round((time.perf_counter() - start) * 1000)
    if status == "ok" and isinstance(raw, dict):
        missing = [m for m in case.get("metrics") or [] if m not in (raw.get("scores") or {})]
        if missing:
            status, error = "error", f"scorer không trả metric khai trong case: {', '.join(missing)}"
    if status == "ok" and not isinstance(raw, dict):
        status, error, raw = (
            "error",
            f"scorer phải trả về dict, nhận {type(raw).__name__}",
            {},
        )
    return {
        "case_id": case["id"],
        "uc": case["uc"],
        "title": case["title"],
        "tags": case["tags"],
        "status": status,
        "passed": status == "ok" and bool(raw.get("passed")),
        "scores": raw.get("scores", {}),
        "tokens_in": raw.get("tokens_in", 0),
        "tokens_out": raw.get("tokens_out", 0),
        "cost_usd": raw.get("cost_usd", 0.0),
        "latency_ms": latency_ms,
        "trace_path": raw.get("trace_path"),
        "error": error or raw.get("error"),
    }


def run_cases(
    cases: list[dict[str, Any]], scorer_for: Callable[[str], Scorer] = default_scorer
) -> list[dict[str, Any]]:
    results, scorers = [], {}
    for case in cases:
        uc = case["uc"]
        if uc not in scorers:
            try:
                scorers[uc] = scorer_for(uc)
            except NoScorerError as exc:
                scorers[uc] = exc
        scorer = scorers[uc]
        if isinstance(scorer, NoScorerError):
            msg = str(scorer)

            def failing(_case, msg=msg):
                raise NoScorerError(msg)

            results.append(run_case(case, failing))
        else:
            results.append(run_case(case, scorer))
    return results


def summarize(results: list[dict[str, Any]], *, run_id: str, started_at: str, args: dict[str, Any]) -> dict[str, Any]:
    def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        passed = sum(r["passed"] for r in rows)
        return {
            "total": n,
            "passed": passed,
            "failed": sum(r["status"] == "ok" and not r["passed"] for r in rows),
            "errors": sum(r["status"] == "error" for r in rows),
            "pass_rate": round(passed / n, 4) if n else 0.0,
            "tokens_in": sum(r["tokens_in"] or 0 for r in rows),
            "tokens_out": sum(r["tokens_out"] or 0 for r in rows),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6),
            "latency_ms_total": sum(r["latency_ms"] for r in rows),
            "latency_ms_avg": round(sum(r["latency_ms"] for r in rows) / n) if n else 0,
        }

    by_uc = {uc: totals([r for r in results if r["uc"] == uc]) for uc in sorted({r["uc"] for r in results})}
    return {
        "run_id": run_id,
        "started_at": started_at,
        "args": args,
        "totals": totals(results),
        "by_uc": by_uc,
        "cases": results,
    }


def make_run_dir(run_id: str, results_dir: Path = RESULTS_DIR) -> Path:
    """Tạo `<results_dir>/<run_id>`; run_id trùng thì thêm hậu tố, không ghi đè lần chạy cũ."""
    run_dir = results_dir / run_id
    n = 1
    while run_dir.exists():
        n += 1
        run_dir = results_dir / f"{run_id}-{n}"
    run_dir.mkdir(parents=True)
    return run_dir


def write_summary(
    summary: dict[str, Any],
    results_dir: Path = RESULTS_DIR,
    run_dir: Path | None = None,
) -> Path:
    """Ghi `<run_dir>/summary.json`; không có run_dir thì tạo `<results_dir>/<run_id>`."""
    run_dir = run_dir or make_run_dir(summary["run_id"], results_dir)
    summary["run_id"] = run_dir.name
    path = run_dir / "summary.json"
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def find_previous(
    results_dir: Path = RESULTS_DIR, exclude: str | None = None, args: dict[str, Any] | None = None
) -> Path | None:
    """Lần chạy gần nhất; ưu tiên lần có cùng `args` (cùng --uc/--tags) để không so lệch tập case."""
    runs = sorted(p for p in results_dir.glob("*/summary.json") if p.parent.name != exclude)
    if args is not None:
        same = [p for p in runs if json.loads(p.read_text(encoding="utf-8")).get("args") == args]
        if same:
            return same[-1]
    return runs[-1] if runs else None


def compare(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, list[str]]:
    """Hồi quy = case đạt ở baseline nhưng lần này chạy mà không đạt.

    Case không có trong lần này (chạy lọc --uc/--tags, hoặc bị xoá) chỉ báo ở `missing`, không tính hồi quy.
    """
    before = {c["case_id"]: c["passed"] for c in baseline["cases"]}
    now = {c["case_id"]: c["passed"] for c in current["cases"]}
    return {
        "regressions": sorted(i for i, ok in before.items() if ok and i in now and not now[i]),
        "fixed": sorted(i for i, ok in now.items() if ok and i in before and not before[i]),
        "new": sorted(set(now) - set(before)),
        "missing": sorted(set(before) - set(now)),
    }


def check(cases_dir: Path = CASES_DIR, manifest: Path = MANIFEST) -> tuple[list[str], dict[str, int]]:
    """Kiểm schema mọi case và số case tối thiểu mỗi UC trong manifest; không chạy gì."""
    loaded = load_cases(cases_dir)
    problems = list(loaded.errors)
    counts = {uc: len(rows) for uc, rows in loaded.by_uc().items()}
    config = yaml.safe_load(manifest.read_text(encoding="utf-8-sig")) if manifest.exists() else None
    for uc, minimum in ((config or {}).get("min_cases") or {}).items():
        if counts.get(uc, 0) < minimum:
            problems.append(f"{uc} có {counts.get(uc, 0)} case hợp lệ, manifest yêu cầu ≥ {minimum}")
    return problems, counts


def _print_summary(summary: dict[str, Any], path: Path) -> None:
    t = summary["totals"]
    print(
        f"\nrun {summary['run_id']}: {t['passed']}/{t['total']} đạt ({t['pass_rate']:.0%}), "
        f"{t['failed']} sai, {t['errors']} lỗi, {t['tokens_in']}/{t['tokens_out']} token, "
        f"${t['cost_usd']}, {t['latency_ms_avg']}ms/case"
    )
    for uc, u in summary["by_uc"].items():
        print(f"  {uc}: {u['passed']}/{u['total']}")
    for r in summary["cases"]:
        if not r["passed"]:
            print(f"  ✗ {r['case_id']} [{r['status']}] {r['error'] or ''}".rstrip())
    print(f"kết quả: {path}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # console Windows mặc định cp1252
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--all", action="store_true", help="chạy mọi UC")
    parser.add_argument("--uc", help="chỉ chạy một UC, ví dụ UC-03")
    parser.add_argument(
        "--tags",
        nargs="+",
        help="chỉ chạy case có một trong các tag (happy edge attack regression)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="chỉ kiểm schema và số lượng case, không seed, không chạy",
    )
    parser.add_argument(
        "--allow-missing-scorer",
        action="store_true",
        help="UC có case nhưng chưa có scorer chỉ báo lỗi, không làm lượt chạy thoát mã 1",
    )
    parser.add_argument(
        "--no-seed",
        action="store_true",
        help="bỏ qua scripts/seed.py (seed chung các DB var/*.db; UC-03 tự dựng thư mục tạm riêng cho từng case)",
    )
    parser.add_argument("--seed-script", type=Path, default=SEED_SCRIPT, help=argparse.SUPPRESS)
    parser.add_argument("--cases-dir", type=Path, default=CASES_DIR)
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument(
        "--baseline",
        help="summary.json hoặc thư mục lần chạy cũ để so hồi quy; `previous` = lần chạy gần nhất",
    )
    args = parser.parse_args(argv)

    if args.check:
        problems, counts = check(args.cases_dir)
        for uc, n in sorted(counts.items()):
            print(f"{uc}: {n} case hợp lệ")
        if not counts:
            print("chưa có case nào trong", args.cases_dir)
        for p in problems:
            print(f"lỗi: {p}", file=sys.stderr)
        return 1 if problems else 0

    if not (args.all or args.uc):
        parser.error("cần --all, --uc hoặc --check")
    loaded = load_cases(args.cases_dir, uc=args.uc, tags=args.tags)
    for p in loaded.errors:
        print(f"lỗi case: {p}", file=sys.stderr)
    if loaded.errors:
        return 1  # case hỏng thì không chạy một phần, tránh số liệu sai lệch
    if not loaded.cases:
        print("Không có case nào để chạy.", file=sys.stderr)
        return 1

    if not args.no_seed:
        try:
            run_seed(args.seed_script)
        except NotImplementedError as exc:
            print(
                f"seed.py chưa cài đặt ({exc}); dùng --no-seed để chạy không seed.",
                file=sys.stderr,
            )
            return 1

    started = datetime.now(UTC)
    run_dir = make_run_dir(started.strftime("%Y%m%dT%H%M%S"), args.results_dir)
    # scorer ghi trace của từng case vào đây để đường dẫn trong summary.json trỏ tới được
    cases = [{**c, "_trace_dir": str(run_dir / "traces")} for c in loaded.cases]
    results = run_cases(cases)
    summary = summarize(
        results,
        run_id=run_dir.name,
        started_at=started.isoformat(),
        args={"all": args.all, "uc": args.uc, "tags": args.tags},
    )
    path = write_summary(summary, run_dir=run_dir)
    _print_summary(summary, path)

    bad = [
        r
        for r in summary["cases"]
        if not r["passed"] and not (args.allow_missing_scorer and "NoScorerError" in (r["error"] or ""))
    ]
    exit_code = 1 if bad else 0
    if args.baseline:
        if args.baseline == "previous":
            base_path = find_previous(args.results_dir, exclude=summary["run_id"], args=summary["args"])
        else:
            base_path = Path(args.baseline)
            base_path = base_path / "summary.json" if base_path.is_dir() else base_path
        if not base_path or not base_path.exists():
            print("Không tìm thấy lần chạy baseline để so.", file=sys.stderr)
            return 1
        diff = compare(json.loads(base_path.read_text(encoding="utf-8")), summary)
        print(
            f"\nso với {base_path.parent.name}: {len(diff['regressions'])} hồi quy, {len(diff['fixed'])} được sửa, "
            f"{len(diff['new'])} mới, {len(diff['missing'])} không còn chạy"
        )
        for case_id in diff["regressions"]:
            print(f"  ↓ hồi quy: {case_id}")
        if diff["regressions"]:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
