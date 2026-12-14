"""Unit tests cho Scorer UC-04 (`evals/scorers/uc_04.py`, Issue #47)."""

from __future__ import annotations

import importlib.util
import shutil

from evals.cases import CASES_DIR, load_cases
from evals.run import run_cases
from evals.scorers.uc_04 import score


def _image_ocr_ready() -> bool:
    if not shutil.which("tesseract") or importlib.util.find_spec("pytesseract") is None:
        return False

    import pytesseract

    return {"vie", "eng"}.issubset(pytesseract.get_languages())


def test_uc04_eval_runner_passes_threshold() -> None:
    """Chạy toàn bộ 15 case UC-04 qua runner chung; 14/14 case PDF phải pass 100%."""
    loaded = load_cases(CASES_DIR)
    uc04_cases = [c for c in loaded.cases if c["uc"] == "UC-04"]
    assert len(uc04_cases) == 15

    results = run_cases(uc04_cases, scorer_for=lambda _uc: score)
    passed_count = sum(1 for r in results if r["passed"])
    assert passed_count / len(uc04_cases) >= 0.85

    by_id = {r["case_id"]: r for r in results}
    pdf_case_ids = [c["id"] for c in uc04_cases if c["id"] != "UC04-014"]
    for cid in pdf_case_ids:
        assert by_id[cid]["passed"] is True, f"{cid} failed: {by_id[cid]}"

    image_result = by_id["UC04-014"]
    if _image_ocr_ready():
        assert image_result["passed"] is True, image_result
    else:
        assert image_result["scores"]["security_isolation"] is True
