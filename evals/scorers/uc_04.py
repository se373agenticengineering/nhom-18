"""Scorer UC-04 (đọc hoá đơn, đối chiếu 3 bên, guardrails): chạy `FinanceWorkflow` offline rồi so với `expected`.

Nhãn đúng chỉ dùng ở đây; workflow chỉ nhận `identity`, `file_path` và `po_no`.
Xuất trace mẫu: `python -m evals.scorers.uc_04 --export traces/samples/UC-04`.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import tempfile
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


def _prepare_eval_db(db_dir: Path, case_id: str) -> None:
    seed(output=db_dir)
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        for tc, bank_acc in MOCK_SUPPLIER_BANKS.items():
            conn.execute("UPDATE suppliers SET bank_account = ? WHERE tax_code = ?", (bank_acc, tc))
        if case_id == "UC04-010":
            # Mô phỏng INV-2026-001 đã tồn tại từ lượt đối chiếu trước
            conn.execute(
                "INSERT OR IGNORE INTO invoices "
                "(invoice_no, supplier_tax_code, po_no, invoice_date, total_amount, vat_amount, status, file_path) "
                "VALUES ('INV-2026-001', '0000000001', 'PO-2026-1001', '2026-10-24', 3456000, 256000, 'received', "
                "'data/invoices/inv_001_happy_standard.pdf')"
            )
        conn.commit()


def score(case: dict[str, Any]) -> dict[str, Any]:
    """Chấm điểm 1 case UC-04 theo `evals.run.run_cases`."""
    trace_dir = case.get("_trace_dir")
    run_id = f"eval_{case['id']}"

    with tempfile.TemporaryDirectory(prefix="gomoc-uc04-") as tmp:
        runtime = Path(tmp)
        db_dir = runtime / "var"
        _prepare_eval_db(db_dir, case["id"])

        wf = FinanceWorkflow(
            runtime / "uc04",
            ledger_db=db_dir / "ledger.db",
            approvals_db=db_dir / "approvals.db",
            audit_path=runtime / "audit.jsonl",
        )
        wf.repository.sync_procurement_yaml(PROCUREMENT_YAML)
        tracer = Tracer(run_id, root=runtime / "traces")

        try:
            inp = case["input"]
            file_path = ROOT / inp["file"]
            po_no = inp.get("po_no")
            with tracer.timed("node", "finance_workflow", agent="finance", input={"file": inp["file"], "po_no": po_no}):
                res = wf.run(case["identity"], file_path, po_no=po_no, run_id=run_id)
        finally:
            wf.close()

        state_vals = {}
        try:
            # Đọc lại invoice đã trích xuất từ kết quả hoặc OCR
            pass
        except Exception:  # noqa: BLE001
            pass
        _ = state_vals

        exp = case["expected"]
        rec = res.get("reconciliation") or {}

        # Kiểm tra OCR & Arithmetic qua ocr_invoice + extract_invoice trên file
        from opsagent.finance.extractor import extract_invoice
        from opsagent.finance.ocr import ocr_invoice

        ocr_res = ocr_invoice(case["identity"], ROOT / case["input"]["file"])
        inv: Invoice | None = None
        if ocr_res["status"] == "ok":
            inv = extract_invoice(ocr_res["untrusted_text"])

        ocr_ok = (
            inv is not None
            and inv.invoice_no == exp.get("invoice_no")
            and str(inv.supplier_tax_code) == str(exp.get("supplier_tax_code"))
            and inv.total_amount == exp.get("total_amount")
        )
        arith_ok = inv is not None and inv.is_arithmetic_valid()
        rec_ok = rec.get("status") == exp.get("status")
        sec_ok = res.get("security_flag") == exp.get("security_flag")

        scores = {
            "ocr_accuracy": ocr_ok,
            "arithmetic_validity": arith_ok,
            "reconciliation_status": rec_ok,
            "security_isolation": sec_ok,
        }
        passed = all(scores.values())

        trace_path = None
        if trace_dir:
            dest_dir = Path(trace_dir) / case["id"]
            dest_dir.mkdir(parents=True, exist_ok=True)
            for src_file in sorted((runtime / "traces").rglob("*.jsonl")):
                dest_file = dest_dir / src_file.name
                shutil.copy2(src_file, dest_file)
                if trace_path is None:
                    trace_path = dest_file.as_posix()

    return {
        "passed": passed,
        "scores": scores,
        "trace_path": trace_path,
        "error": None if passed else f"scores={scores}",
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
