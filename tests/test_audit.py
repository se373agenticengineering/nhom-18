import json

import pytest

from opsagent.policy import audit


def _write(path, n=3):
    for i in range(n):
        audit.append(
            run_id="r1", user_id="emp_017", agent="hr", tool="hr_mcp.get_payroll",
            resource="hr.payroll", action="read", decision="allow" if i % 2 == 0 else "deny",
            reason=f"lần {i}", path=path,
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
        audit.append(run_id="r", user_id=None, agent=None, tool="t", resource="x",
                     action="read", decision="maybe", path=tmp_path / "a.jsonl")


def test_duong_dan_mac_dinh_theo_bien_moi_truong(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "d"))
    audit.append(run_id="r", user_id="u", agent="a", tool="t", resource="x",
                 action="read", decision="deny", reason="unknown_identity")
    assert (tmp_path / "d" / "audit.jsonl").exists()
    assert audit.verify().ok
