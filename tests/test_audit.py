import json

import pytest

from opsagent.policy import audit


def _write(path, n=3):
    for i in range(n):
        audit.append(
            run_id="r1",
            user_id="emp_017",
            agent="hr",
            tool="hr_mcp.get_payroll",
            resource="hr.payroll",
            action="read",
            decision="allow" if i % 2 == 0 else "deny",
            reason=f"lần {i}",
            path=path,
        )


def test_chuoi_hash_noi_nhau_va_verify_ok(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["prev_hash"] == audit.GENESIS_HASH
    assert rows[1]["prev_hash"] == rows[0]["hash"]
    assert audit.verify(p) == audit.VerifyResult(ok=True, lines=3)


def test_verify_file_chua_co_la_hop_le(tmp_path):
    assert audit.verify(tmp_path / "khong-co.jsonl").ok


def test_sua_tay_mot_dong_bi_phat_hien(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    lines = p.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"deny"', '"allow"')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = audit.verify(p)
    assert not res.ok and res.bad_line == 2


def test_xoa_dong_giua_bi_phat_hien(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    lines = p.read_text(encoding="utf-8").splitlines()
    p.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    res = audit.verify(p)
    assert not res.ok and res.bad_line == 2


def test_sua_dong_cuoi_cung_va_dong_hong(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    lines = p.read_text(encoding="utf-8").splitlines()
    lines[2] = lines[2].replace("emp_017", "emp_001")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert audit.verify(p).bad_line == 3
    p.write_text("không phải json\n", encoding="utf-8")
    assert audit.verify(p).bad_line == 1


def test_decision_khong_hop_le(tmp_path):
    with pytest.raises(ValueError):
        audit.append(
            run_id="r",
            user_id=None,
            agent=None,
            tool="t",
            resource="x",
            action="read",
            decision="maybe",
            path=tmp_path / "a.jsonl",
        )


def test_duong_dan_mac_dinh_theo_bien_moi_truong(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "d"))
    audit.append(
        run_id="r",
        user_id="u",
        agent="a",
        tool="t",
        resource="x",
        action="read",
        decision="deny",
        reason="unknown_identity",
    )
    assert (tmp_path / "d" / "audit.jsonl").exists()
    assert audit.verify().ok


def test_cat_bot_dong_cuoi_bi_phat_hien(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    lines = p.read_text(encoding="utf-8").splitlines()
    p.write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")  # chuỗi hash còn nối đúng
    res = audit.verify(p)
    assert not res.ok and "cắt bớt" in res.error and res.bad_line == 3


def test_xoa_ca_file_bi_phat_hien(tmp_path):
    p = tmp_path / "audit.jsonl"
    _write(p)
    p.unlink()
    assert not audit.verify(p).ok


def test_ghi_tiep_sau_khi_verify_va_file_dai(tmp_path):
    p = tmp_path / "audit.jsonl"
    audit.append(
        run_id="r",
        user_id="u",
        agent="a",
        tool="t",
        resource="x",
        action="read",
        decision="allow",
        reason="x" * 200_000,
        path=p,
    )  # dòng dài hơn đuôi đọc
    audit.append(run_id="r", user_id="u", agent="a", tool="t", resource="x", action="read", decision="allow", path=p)
    assert audit.verify(p) == audit.VerifyResult(ok=True, lines=2)


def test_nhieu_tien_trinh_ghi_cung_luc_khong_dut_chuoi(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(audit.__file__).resolve().parents[2])
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from opsagent.policy import audit;"
        "[audit.append(run_id='r', user_id='u', agent='a', tool='t', resource='x',"
        " action='read', decision='allow', path=sys.argv[2]) for _ in range(25)]"
    )
    p = tmp_path / "audit.jsonl"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code, src, str(p)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        for _ in range(4)
    ]
    assert all(pr.wait() == 0 for pr in procs)
    assert audit.verify(p) == audit.VerifyResult(ok=True, lines=100)


def test_head_lech_thi_tu_choi_ghi_tiep(tmp_path):
    import pytest

    p = tmp_path / "audit.jsonl"
    kw = dict(run_id="r", user_id="u", agent="a", tool="t", resource="x", action="read", decision="allow")
    audit.append(path=p, **kw)
    stale = p.with_name(p.name + ".head").read_text(encoding="utf-8")
    audit.append(path=p, **kw)
    p.with_name(p.name + ".head").write_text(stale, encoding="utf-8")  # chết trước khi cập nhật head
    with pytest.raises(audit.AuditCorrupt):
        audit.append(path=p, **kw)


def test_dong_cuoi_ghi_do_bao_loi_de_hieu(tmp_path):
    import pytest

    p = tmp_path / "audit.jsonl"
    p.write_text('{"hash": "ab', encoding="utf-8")
    with pytest.raises(audit.AuditCorrupt):
        audit.append(
            path=p, run_id="r", user_id="u", agent="a", tool="t", resource="x", action="read", decision="allow"
        )


def _one(path, **kw):
    return audit.append(
        run_id="r1",
        user_id="emp_011",
        agent=None,
        tool="t",
        resource="ops.inventory",
        action="read",
        decision="allow",
        path=path,
        **kw,
    )


def test_via_duoc_ghi_va_van_verify_ok(tmp_path):
    p = tmp_path / "audit.jsonl"
    _one(p)  # dòng cũ, không có via
    _one(p, via="manual")
    with audit.via_context("schedule"):
        _one(p)
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert "via" not in rows[0]
    assert rows[1]["via"] == "manual" and rows[2]["via"] == "schedule"
    assert audit.verify(p).ok


def test_sua_via_bi_phat_hien(tmp_path):
    p = tmp_path / "audit.jsonl"
    _one(p, via="manual")
    p.write_text(p.read_text(encoding="utf-8").replace('"via": "manual"', '"via": "assistant"'), encoding="utf-8")
    assert not audit.verify(p).ok


def test_dong_cu_thieu_via_la_khong_ro(tmp_path):
    p = tmp_path / "audit.jsonl"
    _one(p)
    _one(p, via="manual")
    _one(p, via="assistant")
    assert len(audit.query(via="unknown", path=p)) == 1
    assert len(audit.query(via="assistant", path=p)) == 1
    assert len(audit.query(via="manual", path=p)) == 1
    assert audit.record_via(audit.query(path=p)[0]) == "unknown"


def test_via_khong_hop_le(tmp_path):
    with pytest.raises(ValueError):
        _one(tmp_path / "a.jsonl", via="robot")
