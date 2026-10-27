"""Test B2: gen_logs, helper SDK, sandbox Docker, plugin. Không gọi API LLM thật."""
import json
import re
import sys
from pathlib import Path

import pytest

from agent import Agent, AgentConfig, LLMResponse, ToolCall, ToolRegistry, Usage
from codemode import plugin as plugin_mod
from codemode.plugin import CodeModePlugin, NativeLogToolsPlugin, _strip_fences
from codemode.runtime import tools as sdk
from codemode.sandbox import SandboxConfig, docker_available, ensure_image, run_python

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import bench_codemode  # noqa: E402
import gen_logs  # noqa: E402

HAS_DOCKER = docker_available()
needs_docker = pytest.mark.skipif(not HAS_DOCKER, reason="no docker")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)

    def chat(self, messages, tools):
        return self.responses.pop(0)


@pytest.fixture(scope="module")
def logs(tmp_path_factory):
    """Bộ log nhỏ (đủ sự cố) sinh một lần cho cả module."""
    out = tmp_path_factory.mktemp("data") / "logs"
    gen_logs.generate(out, lines=1500, seed=42, test_log=True)
    return out


# ------------------------------------------------------------------ 1. gen_logs
def test_gen_logs_structure_and_format(logs):
    files = sorted(p.relative_to(logs).as_posix() for p in logs.glob("*/*.log"))
    assert len(files) == 15  # 5 service x 3 ngày
    assert {f.split("/")[0] for f in files} == set(gen_logs.SERVICES)
    n = 0
    for f in logs.glob("*/*.log"):
        for line in f.read_text(encoding="utf-8").splitlines():
            row = gen_logs.parse_line(line)
            assert row is not None, line
            assert row["service"] == f.parent.name and row["ts"].startswith(f.stem)
            n += 1
    assert n >= 5 * 1500


def test_gen_logs_default_size_over_50k(tmp_path):
    gen_logs.generate(tmp_path / "logs", seed=1)
    total = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in (tmp_path / "logs").glob("*/*.log"))
    assert total >= 50_000


def test_gen_logs_level_mix(logs):
    levels = {"INFO": 0, "WARN": 0, "ERROR": 0}
    for f in logs.glob("*/*.log"):
        for line in f.read_text(encoding="utf-8").splitlines():
            levels[gen_logs.parse_line(line)["level"]] += 1
    total = sum(levels.values())
    assert levels["INFO"] / total > 0.85
    assert 0.03 < levels["WARN"] / total < 0.08
    assert levels["ERROR"] / total < 0.12


def test_gen_logs_reproducible(tmp_path):
    gen_logs.generate(tmp_path / "a", lines=600, seed=7)
    gen_logs.generate(tmp_path / "b", lines=600, seed=7)
    gen_logs.generate(tmp_path / "c", lines=600, seed=8)
    read = lambda d: {p.relative_to(d).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}  # noqa: E731
    assert read(tmp_path / "a") == read(tmp_path / "b")
    assert read(tmp_path / "a") != read(tmp_path / "c")


def test_answers_match_independent_recount(logs):
    """Đếm lại bằng code độc lập (regex/Counter thô, không dùng parse_line/compute_answers)."""
    ans = json.loads((logs / "_answers.json").read_text(encoding="utf-8"))
    err_svc, err_code, first_pool = {}, {}, None
    timeouts = {"gateway": set(), "auth": set()}
    for f in logs.glob("*/*.log"):
        svc = f.parent.name
        for line in f.read_text(encoding="utf-8").splitlines():
            ts, level = line.split(" ")[0], line.split(" ")[1]
            if level == "ERROR":
                err_svc[svc] = err_svc.get(svc, 0) + 1
                code = re.search(r"code=(\S+)", line).group(1)
                err_code[code] = err_code.get(code, 0) + 1
            if "timeout" in line.split('msg="')[1] and svc in timeouts:
                timeouts[svc].add(re.search(r"request_id=(\S+)", line).group(1))
            if "connection pool exhausted" in line and (first_pool is None or ts < first_pool[0]):
                first_pool = (ts, svc)
    top = max(err_svc, key=err_svc.get)
    assert ans["top_error_service"] == {"service": top, "count": err_svc[top]}
    assert sorted(err_svc.values())[-1] > sorted(err_svc.values())[-2]
    ranked = sorted(err_code, key=err_code.get, reverse=True)
    assert ans["top_error_codes"]["codes"] == ranked[:3]
    assert err_code[ranked[2]] > err_code[ranked[3]]
    assert ans["pool_exhausted_first"] == {"timestamp": first_pool[0], "service": first_pool[1]}
    assert ans["timeout_gateway_and_auth"]["request_ids"] == sorted(timeouts["gateway"] & timeouts["auth"])
    assert len(ans["timeout_gateway_and_auth"]["request_ids"]) == 4


def test_incident_shape(logs):
    ans = json.loads((logs / "_answers.json").read_text(encoding="utf-8"))
    assert ans["top_error_service"]["service"] == "payments"
    assert ans["pool_exhausted_first"]["service"] == "payments"  # orders chỉ nhắc SAU, không đoạt "lần đầu"
    assert set(ans) >= {key for key, _ in bench_codemode.QUESTION_ITEMS}


def test_test_log(logs):
    tl = logs.parent / "auth.test.log"
    text = tl.read_text(encoding="utf-8")
    assert 6500 <= len(text.splitlines()) <= 7500
    assert len(re.findall(r"^tests/\S+ FAILED$", text, re.M)) == 3
    assert len(list(logs.glob("*.test.log"))) == 0  # không lẫn vào thư mục log của B2


# ------------------------------------------------------------------ 2. helper SDK (ngoài container)
@pytest.fixture
def sdk_root(tmp_path, monkeypatch):
    root = tmp_path / "data"
    (root / "svc").mkdir(parents=True)
    (root / "svc" / "a.log").write_text("one\ntwo ERROR\nthree\n", encoding="utf-8")
    (root / "svc" / "b.log").write_text("ERROR again\n", encoding="utf-8")
    (root / "svc" / "c.txt").write_text("ERROR but not log\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("top secret", encoding="utf-8")
    monkeypatch.setenv("DATA_ROOT", str(root))
    return root


def test_sdk_list_read_grep(sdk_root):
    assert sdk.list_files("**/*.log") == ["svc/a.log", "svc/b.log"]
    assert sdk.read_file("svc/a.log") == "one\ntwo ERROR\nthree\n"
    assert sdk.read_file(f"{sdk_root.as_posix()}/svc/a.log").startswith("one")  # đường dẫn tuyệt đối dưới root
    hits = sdk.grep("ERROR")
    assert [(h["file"], h["line_no"]) for h in hits] == [("svc/a.log", 2), ("svc/b.log", 1)]
    assert len(sdk.grep("ERROR", max_hits=1)) == 1
    assert [h["file"] for h in sdk.grep("ERROR", "svc/*.txt")] == ["svc/c.txt"]


@pytest.mark.parametrize("bad", ["../secret.txt", "svc/../../secret.txt", "/etc/passwd"])
def test_sdk_blocks_escape(sdk_root, bad):
    with pytest.raises(PermissionError):
        sdk.read_file(bad)


def test_sdk_blocks_glob_escape(sdk_root):
    with pytest.raises(PermissionError):
        sdk.list_files("../*")
    with pytest.raises(PermissionError):
        sdk.grep("x", "../*")


def test_sdk_symlink_out_blocked(sdk_root, tmp_path):
    link = sdk_root / "svc" / "link.log"
    try:
        link.symlink_to(tmp_path / "secret.txt")
    except OSError:
        pytest.skip("không tạo được symlink (thiếu quyền trên Windows)")
    with pytest.raises(PermissionError):
        sdk.read_file("svc/link.log")
    assert "svc/link.log" not in sdk.list_files("**/*.log")


# ------------------------------------------------------------------ 3, 4. sandbox thật (cần Docker)
@pytest.fixture(scope="module")
def image():
    ensure_image()


@needs_docker
def test_sandbox_basic(image):
    r = run_python("print(1+1)", SandboxConfig())
    assert r.stdout == "2" and r.exit_code == 0 and not r.timed_out and not r.truncated


@needs_docker
def test_sandbox_error_has_stderr(image):
    r = run_python("raise ValueError('boom')", SandboxConfig())
    assert r.exit_code != 0 and "ValueError: boom" in r.stderr


@needs_docker
def test_sandbox_no_network(image):
    code = ("import socket\ntry:\n    socket.create_connection(('1.1.1.1', 80), timeout=3)\n    print('CONNECTED')\n"
            "except OSError as e:\n    print('BLOCKED')\n")
    assert run_python(code, SandboxConfig()).stdout == "BLOCKED"


@needs_docker
def test_sandbox_data_read_only_and_helper(logs, image):
    cfg = SandboxConfig(mounts={str(logs): "/data"})
    r = run_python("import tools\nprint(len(tools.list_files('**/*.log')))\n"
                   "try:\n    open('/data/x', 'w')\nexcept OSError:\n    print('RO')\n", cfg)
    assert r.stdout.splitlines() == ["15", "RO"]


@needs_docker
def test_sandbox_blocks_reading_outside_data(logs, image):
    cfg = SandboxConfig(mounts={str(logs): "/data"})
    r = run_python("import tools\ntry:\n    tools.read_file('../etc/passwd')\nexcept PermissionError:\n    print('DENIED')", cfg)
    assert r.stdout == "DENIED"


@needs_docker
def test_sandbox_timeout(image):
    r = run_python("while True: pass", SandboxConfig(timeout_s=3))
    assert r.timed_out and r.exit_code == 124 and r.duration_s < 15


@needs_docker
def test_sandbox_memory_limit(image):
    r = run_python("x = bytearray(1024**3)\nprint('ALLOCATED')", SandboxConfig(memory="128m"))
    assert "ALLOCATED" not in r.stdout and r.exit_code != 0


@needs_docker
def test_sandbox_output_truncated(image):
    r = run_python("print('x' * 100_000)", SandboxConfig(max_output_chars=4000))
    assert r.truncated and len(r.stdout) == 4000


@needs_docker
def test_sandbox_output_flood_is_killed(image):
    r = run_python("while True: print('y' * 1000)", SandboxConfig(timeout_s=20))
    assert r.truncated and not r.timed_out and len(r.stdout) == 4000


# ------------------------------------------------------------------ 5, 6. plugin
def _agent_with(plugin, *responses):
    return Agent(AgentConfig(), client=FakeClient(responses), registry=ToolRegistry(), plugins=[plugin])


def test_plugin_registers_tools(logs):
    reg = ToolRegistry()
    CodeModePlugin(logs).tools(reg)
    NativeLogToolsPlugin(logs).tools(reg)
    assert set(reg.names()) == {"run_code", "list_logs", "read_log"}
    run_code = next(s for s in reg.schemas() if s["function"]["name"] == "run_code")["function"]
    assert run_code["parameters"]["required"] == ["code"]
    assert "tools.grep" in run_code["description"]


@needs_docker
def test_codemode_plugin_result_is_only_stdout(logs, image):
    code = "import tools\nprint(len(tools.grep('ERROR', max_hits=10**9)) > 0)"
    agent = _agent_with(CodeModePlugin(logs),
                        LLMResponse("", [ToolCall("c1", "run_code", {"code": code})], Usage(10, 5)),
                        LLMResponse("xong", [], Usage(12, 2)))
    agent.run("hỏi")
    tool_msg = next(m for m in agent.history if m["role"] == "tool")
    assert tool_msg["content"] == "True"
    assert max(len(m.get("content") or "") for m in agent.history) < 3000  # raw log không vào history


@needs_docker
def test_codemode_plugin_reports_errors_and_notes(logs, image):
    # Functional output checks must allow Docker Desktop startup overhead.
    # Keep the deliberately short deadline on a separate timeout-only plugin.
    p = CodeModePlugin(logs, SandboxConfig(timeout_s=15, max_output_chars=100))
    timeout_plugin = CodeModePlugin(logs, SandboxConfig(timeout_s=3, max_output_chars=100))
    out = p.run("raise KeyError('k')")
    assert "[exit_code=1]" in out and "KeyError" in out
    assert "[timeout" in timeout_plugin.run("while True: pass")
    assert "[output bị cắt" in p.run("print('z' * 1000)")
    assert p.run("pass").startswith("(chương trình chạy xong")


def test_codemode_docker_unavailable_returns_error(logs, monkeypatch):
    monkeypatch.setattr(plugin_mod, "docker_available", lambda: False)
    agent = _agent_with(CodeModePlugin(logs),
                        LLMResponse("", [ToolCall("c1", "run_code", {"code": "print(1)"})], Usage(1, 1)),
                        LLMResponse("không chạy được", [], Usage(1, 1)))
    assert agent.run("hỏi") == "không chạy được"  # agent vẫn chạy tiếp
    result = next(m for m in agent.history if m["role"] == "tool")["content"]
    assert result.startswith("ERROR: Docker không sẵn sàng")


def test_codemode_missing_log_dir_returns_error(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_mod, "docker_available", lambda: True)
    assert CodeModePlugin(tmp_path / "nope").run("print(1)").startswith("ERROR: thư mục log")


def test_strip_fences():
    assert _strip_fences("```python\nprint(1)\n```") == "print(1)"
    assert _strip_fences("print(1)") == "print(1)"


def test_native_plugin_returns_whole_file(logs):
    reg = ToolRegistry()
    NativeLogToolsPlugin(logs).tools(reg)
    listing = reg.execute("list_logs", {})
    assert len(listing.splitlines()) == 15
    first = listing.splitlines()[0]
    assert reg.execute("read_log", {"path": first}) == (logs / first).read_text(encoding="utf-8")
    assert reg.execute("read_log", {"path": "../auth.test.log"}).startswith("ERROR:")
    assert reg.execute("read_log", {"path": "nope/x.log"}).startswith("ERROR:")


# ------------------------------------------------------------------ bench
def test_grade():
    truth = {"service": "payments", "count": 2001}
    assert bench_codemode.grade("top_error_service", "payments có 2,001 dòng ERROR", truth)
    assert not bench_codemode.grade("top_error_service", "payments có 1999 dòng", truth)
    assert bench_codemode.grade("top_error_codes", "E1003, E1001, E3001", {"codes": ["E1003", "E1001", "E3001"]})
    assert not bench_codemode.grade("top_error_codes", "E1003, E1001", {"codes": ["E1003", "E1001", "E3001"]})
    ts = {"timestamp": "2026-10-19T14:55:08.012Z", "service": "payments"}
    assert bench_codemode.grade("pool_exhausted_first", "payments lúc 14:55:08", ts)
    ids = {"request_ids": ["req-aaaaaaaa", "req-bbbbbbbb"]}
    assert bench_codemode.grade("timeout_gateway_and_auth", "req-aaaaaaaa và req-bbbbbbbb", ids)
    assert not bench_codemode.grade("timeout_gateway_and_auth", "req-aaaaaaaa, req-bbbbbbbb, req-cccccccc", ids)


@needs_docker
def test_reference_solutions_match_answers(logs, image):
    """Mỗi lời giải Code Mode tham chiếu, chạy trong sandbox thật, phải ra đáp án đúng -> chấm điểm đúng."""
    truth = json.loads((logs / "_answers.json").read_text(encoding="utf-8"))
    p = CodeModePlugin(logs)
    for key, _ in bench_codemode.QUESTION_ITEMS:
        out = p.run(bench_codemode.REFERENCE_CODE[key])
        assert bench_codemode.grade(key, out, truth[key]), (key, out)
