import json

import pytest

from opsagent.core.trace import Tracer, read_trace


def test_span_ghi_mot_dong_va_tra_theo_run_id(tmp_path):
    t = Tracer("run1", root=tmp_path, user_id="emp_017", role="staff", department="ops")
    with t.span("tool", "inventory.get_stock", agent="ops", input={"sku": "A1"}) as s:
        s.set_output({"qty": 3})
        s.set_usage(10, 5, 0.001)

    lines = [json.loads(x) for x in t.path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1
    r = lines[0]
    assert r["run_id"] == "run1" and r["kind"] == "tool" and r["user_id"] == "emp_017"
    assert r["output"] == {"qty": 3} and r["tokens_in"] == 10

    assert read_trace("run1", tmp_path) == lines
    assert read_trace("khac", tmp_path) == []


def test_span_long_nhau_co_parent_va_sap_theo_thoi_gian(tmp_path):
    t = Tracer("run2", root=tmp_path)
    with t.span("node", "classify") as outer:
        with t.span("llm", "call") as inner:
            pass
    spans = read_trace("run2", tmp_path)
    assert [s["name"] for s in spans] == ["classify", "call"]
    assert spans[1]["parent_span_id"] == outer.span_id == spans[0]["span_id"]
    assert spans[0]["parent_span_id"] is None
    assert inner.span_id != outer.span_id


def test_loi_van_duoc_ghi_roi_nem_lai(tmp_path):
    t = Tracer("run3", root=tmp_path)
    with pytest.raises(RuntimeError):
        with t.span("tool", "boom"):
            raise RuntimeError("hỏng")
    (r,) = read_trace("run3", tmp_path)
    assert "RuntimeError: hỏng" in r["output"]["error"]


def test_kind_la_phai_hop_le(tmp_path):
    with pytest.raises(ValueError):
        with Tracer("run4", root=tmp_path).span("bat-ky", "x"):
            pass
