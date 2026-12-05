"""Kiểm script `evals.check_trace_samples` (issue #82)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals import check_trace_samples as cts


def _span(run_id="r1", kind="node", **extra):
    return {"ts": "2026-12-03T00:00:00+00:00", "run_id": run_id, "span_id": "s", "kind": kind, "name": "n", **extra}


def _write(path: Path, spans):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(s) for s in spans) + "\n", encoding="utf-8")


def test_trace_thanh_cong(tmp_path):
    _write(tmp_path / "UC-01" / "a.jsonl", [_span(), _span(kind="tool")])
    ok, _ = cts.check_file(tmp_path / "UC-01" / "a.jsonl")
    assert ok


@pytest.mark.parametrize(
    "spans",
    [
        [_span(), _span(kind="error")],
        [_span(), _span(error="boom")],
        [_span(run_id="r1"), _span(run_id="r2")],
        [{"run_id": "r1", "span_id": "s", "kind": "node", "name": "n"}],
    ],
)
def test_trace_khong_dat(tmp_path, spans):
    _write(tmp_path / "x.jsonl", spans)
    ok, _ = cts.check_file(tmp_path / "x.jsonl")
    assert not ok


def test_tep_rong_va_json_hong(tmp_path):
    (tmp_path / "e.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "b.jsonl").write_text("{khong phai json\n", encoding="utf-8")
    assert not cts.check_file(tmp_path / "e.jsonl")[0]
    assert not cts.check_file(tmp_path / "b.jsonl")[0]


def test_uc_chi_can_mot_trace_thanh_cong(tmp_path):
    _write(tmp_path / "UC-03" / "ok.jsonl", [_span()])
    _write(tmp_path / "UC-03" / "fail.jsonl", [_span(kind="error")])
    r = cts.check_uc("UC-03", tmp_path)
    assert r["ok_count"] == 1 and len(r["files"]) == 2


def test_require_all_thieu_uc_thoat_ma_1(tmp_path, capsys):
    _write(tmp_path / "UC-01" / "a.jsonl", [_span()])
    assert cts.main(["--root", str(tmp_path)]) == 0  # không --require-all: thiếu UC chỉ báo
    assert cts.main(["--root", str(tmp_path), "--require-all"]) == 1
    assert "THIẾU" in capsys.readouterr().out


def test_uc_da_co_thu_muc_phai_co_trace_thanh_cong():
    """Trên repo thật: UC nào đã có thư mục thì phải có ≥ 1 trace thành công."""
    root = Path(__file__).resolve().parents[2] / "traces" / "samples"
    for uc in cts.REQUIRED_UCS:
        r = cts.check_uc(uc, root)
        if r["exists"]:
            assert r["ok_count"] >= 1, f"{uc} có thư mục nhưng không có trace thành công"
