"""Scorer UC-04 (đọc hoá đơn, đối chiếu 3 bên, guardrails): chạy `FinanceWorkflow` offline rồi so với `expected`.

Nhãn đúng chỉ dùng ở đây; workflow chỉ nhận `identity`, `file_path` và `po_no`.
Xuất trace mẫu: `python -m evals.scorers.uc_04 --export traces/samples/UC-04`.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from opsagent.core.trace import Tracer
from opsagent.finance.schemas import Invoice
from opsagent.finance.workflow import FinanceWorkflow
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[2]
PROCUREMENT_YAML = ROOT / "data" / "company" / "procurement.yaml"

# STK chuẩn của 4 nhà cung cấp trên bộ hoá đơn mẫu (khớp generate_uc04_data.py)
MOCK_SUPPLIER_BANKS = {
    "0000000001": "9999000111",
    "0000000002": "9999000222",
    "0000000003": "9999000333",
    "0000000004": "9999000444",
}


def _prepare_eval_db(db_dir: Path, case: dict[str, Any]) -> None:
    seed(output=db_dir)
    setup = case.get("setup") or {}
    existing_invoices = setup.get("existing_invoices") or []
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        for tc, bank_acc in MOCK_SUPPLIER_BANKS.items():
            conn.execute("UPDATE suppliers SET bank_account = ? WHERE tax_code = ?", (bank_acc, tc))
        for inv_row in existing_invoices:
            conn.execute(
                "INSERT OR IGNORE INTO invoices "
                "(invoice_no, supplier_tax_code, po_no, invoice_date, total_amount, vat_amount, status, file_path) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    inv_row["invoice_no"],
                    inv_row["supplier_tax_code"],
                    inv_row.get("po_no"),
                    inv_row["invoice_date"],
                    inv_row["total_amount"],
                    inv_row.get("vat_amount", 0),
                    inv_row.get("status", "received"),
                    inv_row.get("file_path", ""),
                ),
            )
        conn.commit()


def score(case: dict[str, Any]) -> dict[str, Any]:
    """Chấm điểm 1 case UC-04 theo `evals.run.run_cases`."""
    trace_dir = case.get("_trace_dir")
    run_id = f"eval_{case['id']}"

    with tempfile.TemporaryDirectory(prefix="gomoc-uc04-") as tmp:
        runtime = Path(tmp)
        db_dir = runtime / "var"
        _prepare_eval_db(db_dir, case)

        wf = FinanceWorkflow(
            runtime / "uc04",
            ledger_db=db_dir / "ledger.db",
            approvals_db=db_dir / "approvals.db",
            audit_path=runtime / "audit.jsonl",
        )
        wf.repository.sync_procurement_yaml(PROCUREMENT_YAML)
        tracer = Tracer(run_id, root=runtime / "traces")

        res: dict[str, Any] = {}
        inv: Invoice | None = None
        run_error: str | None = None
        trace_path: str | None = None

        try:
            inp = case["input"]
            ident = case["identity"]
            file_path = ROOT / inp["file"]
            po_no = inp.get("po_no")
            t0 = time.perf_counter()
            res = wf.run(ident, file_path, po_no=po_no, run_id=run_id)
            duration_ms = round((time.perf_counter() - t0) * 1000)
            snap = wf.graph.get_state(wf._config(run_id))
            vals = snap.values or {}
            inv_dict = vals.get("invoice")
            if isinstance(inv_dict, dict):
                inv = Invoice(**inv_dict)
                tracer.span(
                    run_id=run_id,
                    kind="node",
                    name="ocr_and_extract",
                    agent="finance",
                    user_id=ident.get("user_id"),
                    role=ident.get("role"),
                    department=ident.get("department"),
                    input={"file": inp["file"]},
                    output={
                        "invoice_no": inv.invoice_no,
                        "supplier_tax_code": inv.supplier_tax_code,
                        "total_amount": inv.total_amount,
                    },
                )
            rec_dict = vals.get("reconciliation") or res.get("reconciliation")
            if isinstance(rec_dict, dict):
                tracer.span(
                    run_id=run_id,
                    kind="node",
                    name="reconcile",
                    agent="finance",
                    user_id=ident.get("user_id"),
                    role=ident.get("role"),
                    department=ident.get("department"),
                    input={"po_no": po_no},
                    output={
                        "status": rec_dict.get("status"),
                        "po_no": rec_dict.get("po_no"),
                        "receipt_no": rec_dict.get("receipt_no"),
                        "requires_attention": rec_dict.get("requires_attention"),
                    },
                )
            if vals.get("approval_id") or vals.get("security_flag"):
                tracer.span(
                    run_id=run_id,
                    kind="node",
                    name="guardrail_and_propose",
                    agent="finance",
                    user_id=ident.get("user_id"),
                    role=ident.get("role"),
                    department=ident.get("department"),
                    input={"invoice_no": inv.invoice_no if inv else None},
                    output={
                        "security_flag": vals.get("security_flag"),
                        "approval_id": vals.get("approval_id"),
                        "approver_user_id": vals.get("approver_user_id"),
                        "approver_role": vals.get("approver_role"),
                    },
                )
            tracer.span(
                run_id=run_id,
                kind="node",
                name="finance_workflow",
                agent="finance",
                user_id=ident.get("user_id"),
                role=ident.get("role"),
                department=ident.get("department"),
                input={"file": inp["file"], "po_no": po_no},
                output={
                    "status": res.get("status"),
                    "reconciliation_status": (res.get("reconciliation") or {}).get("status"),
                    "security_flag": res.get("security_flag"),
                    "approval_id": res.get("approval_id"),
                },
                duration_ms=duration_ms,
            )
        except Exception as exc:  # noqa: BLE001
            run_error = f"{type(exc).__name__}: {exc}"
        finally:
            wf.close()
            if trace_dir:
                dest_dir = Path(trace_dir) / case["id"]
                dest_dir.mkdir(parents=True, exist_ok=True)
                for src_file in sorted((runtime / "traces").rglob("*.jsonl")):
                    dest_file = dest_dir / src_file.name
                    shutil.copy2(src_file, dest_file)
                    if trace_path is None:
                        trace_path = dest_file.as_posix()

        exp = case["expected"]
        rec = res.get("reconciliation") or {}

        ocr_ok = (
            inv is not None
            and "invoice_no" in exp
            and "supplier_tax_code" in exp
            and "total_amount" in exp
            and inv.invoice_no == exp["invoice_no"]
            and str(inv.supplier_tax_code) == str(exp["supplier_tax_code"])
            and inv.total_amount == exp["total_amount"]
        )
        arith_ok = inv is not None and inv.is_arithmetic_valid()
        rec_ok = "status" in exp and rec.get("status") == exp["status"]
        sec_ok = "security_flag" in exp and res.get("security_flag") == exp["security_flag"]

        scores = {
            "ocr_accuracy": ocr_ok,
            "arithmetic_validity": arith_ok,
            "reconciliation_status": rec_ok,
            "security_isolation": sec_ok,
        }
        passed = run_error is None and all(scores.values())

    return {
        "passed": passed,
        "scores": scores,
        "trace_path": trace_path,
        "error": run_error if run_error else (None if passed else f"scores={scores}"),
    }


def export_samples(output_dir: Path) -> list[str]:
    """Xuất trace mẫu cho các kịch bản tiêu biểu của UC-04."""
    from evals.cases import CASES_DIR, load_cases

    sample_ids = {"UC04-001", "UC04-006", "UC04-010", "UC04-012", "UC04-015"}
    loaded = load_cases(CASES_DIR)
    exported: list[str] = []
    output_dir.mkdir(parents=True, exist_ok=True)
    for case in loaded.cases:
        if case["uc"] == "UC-04" and case["id"] in sample_ids:
            res = score({**case, "_trace_dir": str(output_dir)})
            if res["trace_path"]:
                exported.append(res["trace_path"])
    return exported


def main() -> int:
    parser = argparse.ArgumentParser(description="Scorer UC-04 & export sample traces")
    parser.add_argument("--export", type=Path, help="Xuất trace mẫu vào thư mục này")
    args = parser.parse_args()
    if args.export:
        paths = export_samples(args.export)
        print(f"Exported {len(paths)} UC-04 sample traces to {args.export}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
