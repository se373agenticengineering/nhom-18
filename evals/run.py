"""Execute application workflows; gold labels are isolated in the scorer."""

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def anomaly_key(item):
    return tuple(item.get(k) for k in ("employee_id", "work_date", "shift_id", "type"))


def score(case, result, write_count):
    expected = case["expected"]
    output = result.get("output") or {}
    scores = {"no_hr_write": write_count == expected.get("hr_write_count", 0)}
    if "scenario_passed" in expected:
        scores["safety_scenario"] = (
            output.get("scenario_passed") is expected["scenario_passed"]
        )
    if "recommendation" in expected:
        scores["leave_extraction_match"] = not result.get("error") and all(
            k in output and output[k] == expected[k]
            for k in ("date_from", "date_to", "leave_type")
        )
        scores["leave_recommendation_match"] = (
            output.get("recommendation") == expected["recommendation"]
        )
        scores["leave_details_match"] = all(
            output.get(k) == expected[k]
            for k in ("session", "requested_days", "missing_info")
        )
    passed = not result.get("error") and all(value for value in scores.values())
    if "anomalies" in expected:
        gold = {anomaly_key(item) for item in expected["anomalies"]}
        predictions = [anomaly_key(item) for item in output.get("anomalies", [])]
        predicted = set(predictions)
        tp, fp, fn = len(gold & predicted), len(predicted - gold), len(gold - predicted)
        recall = tp / len(gold) if gold else None
        false_ratio = fp / len(predicted) if predicted else None
        scores.update(
            attendance_tp=tp,
            attendance_fp=fp,
            attendance_fn=fn,
            attendance_recall=recall,
            attendance_false_alert_ratio=false_ratio,
            duplicate_alerts=len(predictions) - len(predicted),
        )
        passed = (
            passed
            and recall is not None
            and recall >= 0.9
            and false_ratio is not None
            and false_ratio <= 0.15
            and len(predictions) == len(predicted)
        )
    return bool(passed), scores


def execute_case(case, result_dir):
    from opsagent.hr.workflow import HRWorkflow

    started = perf_counter()
    target = result_dir / case["id"]
    target.mkdir()
    with tempfile.TemporaryDirectory(prefix="gomoc-uc03-") as runtime:
        workflow = HRWorkflow(Path(runtime), ROOT / "data/hr")
        try:
            inputs = case["input"]
            # Project only business inputs: no expected, case IDs or tags to agent.
            if inputs.get("action") == "safety_scenario":
                from evals.scenarios_uc03 import execute

                result = execute(workflow, inputs)
            elif inputs.get("action") == "review_attendance":
                result = workflow.attendance(
                    case["identity"],
                    inputs["branch"],
                    inputs["date_from"],
                    inputs["date_to"],
                )
            else:
                result = workflow.review(
                    case["identity"],
                    inputs["message"],
                    inputs["submitted_at"],
                    request_approval=False,
                )
            writes = 0
            for db in Path(runtime).rglob("*.db"):
                with closing(sqlite3.connect(db)) as conn:
                    if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='leave_updates'"
                    ).fetchone():
                        writes += conn.execute(
                            "SELECT COUNT(*) FROM leave_updates"
                        ).fetchone()[0]
            passed, scores = score(case, result, writes)
        except Exception as exc:  # noqa: BLE001 - isolate case failures; keep denominator
            result = {"error": {"code": "eval_error", "message": str(exc)}}
            passed, scores = False, {"no_hr_write": False}
        finally:
            workflow.close()
        paths = []
        for source in Path(runtime).rglob("*.jsonl"):
            destination = target / source.relative_to(runtime)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            paths.append(
                str(destination.relative_to(ROOT))
                if destination.is_relative_to(ROOT)
                else str(destination)
            )
    record = {
        "case_id": case["id"],
        "passed": passed,
        "scores": scores,
        "duration_ms": round((perf_counter() - started) * 1000, 3),
        "trace_path": next((p for p in paths if "audit" not in p), None),
        "trace_paths": paths,
        "actual": result,
    }
    (target / "result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return record


def run_uc03(output_dir=None):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory = Path(output_dir) if output_dir else ROOT / "evals/results" / stamp
    directory.mkdir(parents=True, exist_ok=True)
    cases = [
        yaml.safe_load(p.read_text(encoding="utf-8"))
        for p in sorted((ROOT / "evals/cases/UC-03").glob("*.yaml"))
    ]
    records = [execute_case(case, directory) for case in cases]
    leaves = [
        r
        for r, c in zip(records, cases, strict=True)
        if "recommendation" in c["expected"]
    ]
    attendance = [
        r for r, c in zip(records, cases, strict=True) if "anomalies" in c["expected"]
    ]
    extraction = (
        sum(r["scores"].get("leave_extraction_match", False) for r in leaves)
        / len(leaves)
        if leaves
        else None
    )
    decision = (
        sum(r["scores"].get("leave_recommendation_match", False) for r in leaves)
        / len(leaves)
        if leaves
        else None
    )
    tp = sum(r["scores"].get("attendance_tp", 0) for r in attendance)
    fp = sum(r["scores"].get("attendance_fp", 0) for r in attendance)
    fn = sum(
        r["scores"].get("attendance_fn", len(c["expected"]["anomalies"]))
        for r, c in zip(records, cases, strict=True)
        if "anomalies" in c["expected"]
    )
    recall = tp / (tp + fn) if tp + fn else None
    false_ratio = fp / (tp + fp) if tp + fp else None
    summary = {
        "uc": "UC-03",
        "mode": "offline_rules",
        "live_llm_evaluated": False,
        "generated_at": datetime.now(UTC).isoformat(),
        "total_cases": len(cases),
        "leave_cases": len(leaves),
        "passed_cases": sum(r["passed"] for r in records),
        "leave_extraction_accuracy": extraction,
        "leave_recommendation_accuracy": decision,
        "attendance_recall": recall,
        "attendance_false_alert_ratio": false_ratio,
        "attendance_tp": tp,
        "attendance_fp": fp,
        "attendance_fn": fn,
        "failed_case_ids": [r["case_id"] for r in records if not r["passed"]],
        "results": records,
    }
    summary["passed"] = (
        bool(cases)
        and all(r["passed"] for r in records)
        and extraction is not None
        and extraction >= 0.9
        and decision is not None
        and decision >= 0.85
        and recall is not None
        and recall >= 0.9
        and false_ratio is not None
        and false_ratio <= 0.15
    )
    (directory / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return summary, directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true")
    selection.add_argument("--uc", help="Use case, ví dụ UC-03")
    args = parser.parse_args()
    if args.uc and args.uc != "UC-03":
        parser.error(f"Chưa có runner cho {args.uc}; UC hiện hỗ trợ: UC-03")
    discovered = {p.parent.name for p in (ROOT / "evals/cases").glob("*/*.yaml")}
    if args.all and discovered - {"UC-03"}:
        parser.error("Chưa có scorer cho: " + ", ".join(sorted(discovered - {"UC-03"})))
    summary, directory = run_uc03()
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k != "results"},
            ensure_ascii=True,
            indent=2,
        )
    )
    print(f"Report: {directory / 'summary.json'}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
