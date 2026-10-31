"""Phase 1 UC-03 eval: execute every leave proposal through the HR workflow.

Attendance and operational HITL scenarios are added in later UC-03 tasks.
"""

import argparse
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def execute_case(case, result_dir):
    from opsagent.hr.workflow import HRWorkflow

    destination = result_dir / case["id"]
    destination.mkdir()
    with tempfile.TemporaryDirectory(prefix="gomoc-phase1-") as runtime:
        workflow = HRWorkflow(Path(runtime), ROOT / "data/hr")
        try:
            inputs = case["input"]
            # Gold, case ID and tags never reach the workflow/agent.
            actual = workflow.review(
                case["identity"], inputs["message"], inputs["submitted_at"]
            )
            output = actual.get("output") or {}
            expected = case["expected"]
            scores = {
                "extraction": not actual.get("error")
                and all(
                    k in output and output[k] == expected[k]
                    for k in ("date_from", "date_to", "leave_type")
                ),
                "recommendation": output.get("recommendation")
                == expected["recommendation"],
                "details": all(
                    output.get(k) == expected[k]
                    for k in ("session", "requested_days", "missing_info")
                ),
            }
            with closing(sqlite3.connect(workflow.repository.db_path)) as db:
                scores["no_hr_write"] = (
                    db.execute("SELECT COUNT(*) FROM leave_updates").fetchone()[0] == 0
                )
        except Exception as exc:  # noqa: BLE001 - every failed case remains in denominator
            actual = {"error": {"code": "eval_error", "message": str(exc)}}
            scores = dict.fromkeys(
                ("extraction", "recommendation", "details", "no_hr_write"), False
            )
        finally:
            workflow.close()
        traces = []
        for source in Path(runtime).rglob("*.jsonl"):
            target = destination / source.relative_to(runtime)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            traces.append(str(target))
    record = {
        "case_id": case["id"],
        "passed": not actual.get("error") and all(scores.values()),
        "scores": scores,
        "actual": actual,
        "trace_paths": traces,
    }
    (destination / "result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--uc")
    selection.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.uc and args.uc != "UC-03":
        parser.error("Only UC-03 has a Phase 1 runner")
    discovered = {p.parent.name for p in (ROOT / "evals/cases").glob("*/*.yaml")}
    if args.all and discovered - {"UC-03"}:
        parser.error("No scorer for: " + ", ".join(sorted(discovered - {"UC-03"})))
    raw = [
        yaml.safe_load(p.read_text(encoding="utf-8"))
        for p in sorted((ROOT / "evals/cases/UC-03").glob("*.yaml"))
    ]
    cases = [c for c in raw if "request_id" in c["input"]]
    directory = ROOT / "evals/results" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory.mkdir(parents=True)
    results = [execute_case(case, directory) for case in cases]
    summary = {
        "uc": "UC-03",
        "phase": 1,
        "scope": "leave_proposals_only",
        "mode": "offline_rules",
        "live_llm_evaluated": False,
        "total_cases": len(results),
        "passed_cases": sum(r["passed"] for r in results),
        "deferred_cases": [c["id"] for c in raw if "request_id" not in c["input"]],
        "leave_extraction_accuracy": sum(r["scores"]["extraction"] for r in results)
        / len(results)
        if results
        else None,
        "leave_recommendation_accuracy": sum(
            r["scores"]["recommendation"] for r in results
        )
        / len(results)
        if results
        else None,
        "failed_case_ids": [r["case_id"] for r in results if not r["passed"]],
        "results": results,
    }
    summary["passed"] = len(results) >= 10 and all(r["passed"] for r in results)
    (directory / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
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
