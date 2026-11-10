import subprocess
import sys
from pathlib import Path

from opsagent.core.trace import Tracer
from opsagent.policy import audit

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "trace_view.py"


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL
    )


def test_in_trace_theo_vong_va_thut_le(tmp_path):
    t = Tracer("abc", root=tmp_path)
    with t.timed("node", "classify", agent="orchestrator", input={"q": "tồn kho"}):
        with t.timed("tool", "inventory.get_stock", agent="ops") as s:
            s.set_output({"qty": 3})
    with t.timed("node", "aggregate"):
        pass

    res = run("abc", "--root", str(tmp_path))
    assert res.returncode == 0, res.stderr
    out = res.stdout
    assert "vòng 1" in out and "vòng 2" in out
    assert "[node] classify" in out and "  [tool] inventory.get_stock" in out
    assert '{"qty":' in out.replace(" ", "") or '"qty": 3' in out


def test_run_id_khong_ton_tai(tmp_path):
    res = run("khong-co", "--root", str(tmp_path))
    assert res.returncode == 1 and "Không có trace" in res.stderr


def test_verify_audit_phat_hien_sua_tay(tmp_path):
    p = tmp_path / "audit.jsonl"
    for i in range(3):
        audit.append(
            run_id="r",
            user_id="u",
            agent="a",
            tool="t",
            resource="x",
            action="read",
            decision="allow",
            reason=f"l{i}",
            path=p,
        )
    assert run("--verify-audit", "--audit", str(p)).returncode == 0

    lines = p.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"allow"', '"deny"')
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = run("--verify-audit", "--audit", str(p))
    assert res.returncode == 1 and "dòng 2" in res.stderr


def test_nhom_theo_step_cua_agent_loop(tmp_path):
    t = Tracer(root=tmp_path)
    for step in (1, 1, 2):  # span của loop không có parent_span_id
        t.span(run_id="lp", kind="node", name=f"s{step}", agent="hr", step=step)
    t.span(run_id="lp", kind="node", name="end", agent="hr", step=3, stop_reason="done")
    out = run("lp", "--root", str(tmp_path)).stdout
    assert out.count("── vòng") == 3
    assert "vòng 1" in out and "vòng 3" in out and "stop=done" in out
