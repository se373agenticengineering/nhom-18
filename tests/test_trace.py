import json

import pytest

from opsagent.core.trace import Tracer, read_trace


def test_span_ghi_mot_dong_va_tra_theo_run_id(tmp_path):
    t = Tracer("run1", root=tmp_path, user_id="emp_017", role="staff", department="ops")
    with t.timed("tool", "inventory.get_stock", agent="ops", input={"sku": "A1"}) as s:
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
    with t.timed("node", "classify") as outer:
        with t.timed("llm", "call") as inner:
            pass
    spans = read_trace("run2", tmp_path)
    assert [s["name"] for s in spans] == ["classify", "call"]
    assert spans[1]["parent_span_id"] == outer.span_id == spans[0]["span_id"]
    assert spans[0]["parent_span_id"] is None
    assert inner.span_id != outer.span_id


def test_loi_van_duoc_ghi_roi_nem_lai(tmp_path):
    t = Tracer("run3", root=tmp_path)
    with pytest.raises(RuntimeError):
        with t.timed("tool", "boom"):
            raise RuntimeError("hỏng")
    (r,) = read_trace("run3", tmp_path)
    assert "RuntimeError: hỏng" in r["output"]["error"]


def test_kind_la_phai_hop_le(tmp_path):
    with pytest.raises(ValueError):
        with Tracer("run4", root=tmp_path).timed("bat-ky", "x"):
            pass


def test_span_goi_thuong_khop_protocol_cua_agent_loop(tmp_path):
    t = Tracer(root=tmp_path)
    t.span(
        run_id="loop1",
        span_id="s1",
        agent="hr",
        kind="node",
        name="step",
        step=2,
        stop_reason="done",
        input={"q": 1},
        output={"a": 2},
        duration_ms=5,
    )
    t.span(run_id="loop1", kind="tool", name="hr.get")
    a, b = read_trace("loop1", tmp_path)
    assert a["span_id"] == "s1" and a["step"] == 2 and a["stop_reason"] == "done"
    assert b["span_id"] and b["parent_span_id"] is None and "ts" in b
    assert read_trace(t.run_id, tmp_path) == []  # run_id trong record thắng run_id của tracer


def test_kind_sai_bi_chan_truoc_khi_chay_than_with(tmp_path):
    ran = False
    with pytest.raises(ValueError):
        with Tracer("k1", root=tmp_path).timed("bad", "x"):
            ran = True
    assert not ran


def test_run_id_khong_hop_le(tmp_path):
    for bad in ("../x", "a/b", "a*"):
        with pytest.raises(ValueError):
            Tracer(bad, root=tmp_path)
        with pytest.raises(ValueError):
            read_trace(bad, tmp_path)


def test_redact_khoa_nhay_cam(tmp_path):
    t = Tracer("rd", root=tmp_path)
    with t.timed("tool", "x", input={"token": "abc", "n": 1}) as s:
        s.set_output({"rows": [{"salary": 5, "name": "A"}]})
    (sp,) = read_trace("rd", tmp_path)
    assert sp["input"] == {"token": "***", "n": 1}
    assert sp["output"] == {"rows": [{"salary": "***", "name": "A"}]}


def test_parent_span_id_khong_lan_giua_cac_task(tmp_path):
    import asyncio

    t = Tracer("par", root=tmp_path)

    async def child(name):
        with t.timed("node", name):
            await asyncio.sleep(0.01)
            with t.timed("tool", name + "-tool"):
                pass

    async def main():
        await asyncio.gather(child("a"), child("b"))

    asyncio.run(main())
    spans = {s["name"]: s for s in read_trace("par", tmp_path)}
    assert spans["a-tool"]["parent_span_id"] == spans["a"]["span_id"]
    assert spans["b-tool"]["parent_span_id"] == spans["b"]["span_id"]


def test_ghi_song_song_khong_lam_hong_dong(tmp_path):
    """Nhiều luồng ghi cùng một run: mọi dòng vẫn là JSON đầy đủ, không mất span."""
    import threading

    tracer = Tracer("RUN_CONC", root=tmp_path)
    padding = "x" * 2000

    def work(n: int) -> None:
        for i in range(40):
            tracer.span(kind="node", name=f"n{n}-{i}", input={"pad": padding})

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    spans = read_trace("RUN_CONC", root=tmp_path)
    assert len(spans) == 8 * 40
    assert len({s["span_id"] for s in spans}) == 8 * 40


def test_cloud_dual_write_redacts_and_merges_when_local_missing(tmp_path, monkeypatch):
    import opsagent.core.trace as trace_mod

    cloud_rows: list[dict] = []
    fake_url = "postgresql://fake-neon-merge"
    trace_mod._clear_cloud_error(fake_url)

    def fake_write(record, pg_url):
        assert pg_url == fake_url
        cloud_rows.append(dict(record))
        return True

    def fake_read(run_id, pg_url):
        return [r for r in cloud_rows if r["run_id"] == run_id]

    def fake_list(day, pg_url):
        grouped: dict[str, list[dict]] = {}
        for r in cloud_rows:
            if trace_mod.trace_day(r["ts"]) == day:
                grouped.setdefault(r["run_id"], []).append(r)
        return grouped

    monkeypatch.setattr(trace_mod, "_write_cloud_span", fake_write)
    monkeypatch.setattr(trace_mod, "_read_cloud_trace", fake_read)
    monkeypatch.setattr(trace_mod, "_list_cloud_day_traces", fake_list)

    tracer = Tracer(
        "run_cloud_1",
        root=tmp_path,
        user_id="emp_001",
        role="director",
        department="ops",
        postgres_url=fake_url,
    )
    tracer.span(kind="node", name="uc01.classify", agent="orchestrator", input={"api_key": "secret123"})
    assert trace_mod.flush_cloud_traces(timeout=2.0)
    assert len(cloud_rows) == 1
    assert cloud_rows[0]["input"] == {"api_key": "***"}

    day = trace_mod.trace_day(cloud_rows[0]["ts"])
    # Đọc hợp nhất cả local lẫn cloud không bị trùng span_id
    merged = trace_mod.read_trace("run_cloud_1", tmp_path, postgres_url=fake_url)
    assert len(merged) == 1

    # Ngay cả khi file JSONL cục bộ bị xoá, vẫn đọc & liệt kê lại được từ cloud DB
    tracer.path.unlink()
    from_cloud = trace_mod.read_trace("run_cloud_1", tmp_path, postgres_url=fake_url)
    assert len(from_cloud) == 1 and from_cloud[0]["name"] == "uc01.classify"
    by_day = trace_mod.list_day_traces(day, tmp_path, postgres_url=fake_url)
    assert "run_cloud_1" in by_day and len(by_day["run_cloud_1"]) == 1


def test_cloud_trace_write_is_async_and_backs_off_after_error(tmp_path, monkeypatch):
    import time

    import opsagent.core.trace as trace_mod

    fake_url = "postgresql://fake-neon-offline"
    trace_mod._clear_cloud_error(fake_url)
    attempts: list[str] = []

    def slow_broken_pool(pg_url):
        attempts.append(pg_url)
        time.sleep(0.25)
        raise ConnectionError("neon unreachable")

    monkeypatch.setattr(trace_mod, "_get_cloud_pool", slow_broken_pool)
    monkeypatch.setattr(trace_mod, "CLOUD_ERROR_COOLDOWN_S", 30.0)

    tracer = Tracer("run_cloud_err", root=tmp_path, postgres_url=fake_url)
    t0 = time.perf_counter()
    tracer.span(kind="node", name="step1", agent="orchestrator")
    elapsed = time.perf_counter() - t0
    # Ghi Neon chạy qua hàng đợi nền nên không chặn luồng chính của run
    assert elapsed < 0.15

    assert trace_mod.flush_cloud_traces(timeout=2.0)
    assert len(attempts) == 1

    # Trong thời gian cooldown, các span tiếp theo bỏ qua Neon ngay, vẫn ghi JSONL cục bộ đầy đủ
    tracer.span(kind="node", name="step2", agent="orchestrator")
    assert trace_mod.flush_cloud_traces(timeout=1.0)
    assert len(attempts) == 1
    assert [s["name"] for s in read_trace("run_cloud_err", tmp_path)] == ["step1", "step2"]
    trace_mod._clear_cloud_error(fake_url)


def test_trace_day_uses_vietnam_timezone_consistently(tmp_path):
    from opsagent.core.trace import list_day_traces, trace_day

    # 17:30 UTC ngày 11/12/2026 = 00:30 giờ Việt Nam ngày 12/12/2026
    utc_ts = "2026-12-11T17:30:00+00:00"
    assert trace_day(utc_ts) == "2026-12-12"

    tracer = Tracer("run_midnight", root=tmp_path)
    tracer.span(ts=utc_ts, kind="node", name="midnight_span", agent="orchestrator")
    assert (tmp_path / "2026-12-12" / "run_midnight.jsonl").is_file()
    listed = list_day_traces("2026-12-12", tmp_path)
    assert "run_midnight" in listed and len(listed["run_midnight"]) == 1
