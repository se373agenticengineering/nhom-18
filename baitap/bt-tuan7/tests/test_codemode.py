"""Test B2: gen_logs, helper SDK, sandbox Docker, plugin. Không gọi API LLM thật."""
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from agent import Agent, AgentConfig, LLMResponse, ToolCall, ToolRegistry, Usage
from codemode import plugin as plugin_mod
from codemode import sandbox as sandbox_mod
from codemode.plugin import CodeModePlugin, NativeLogToolsPlugin, _strip_fences
from codemode.runtime import tools as sdk
from codemode.sandbox import SandboxConfig, SandboxResult, docker_available, ensure_image, run_python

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


@pytest.fixture(scope="module")
def full_logs(tmp_path_factory):
    """Bộ log đầy đủ (mặc định, seed 42, ~102k dòng) sinh một lần cho cả module."""
    out = tmp_path_factory.mktemp("full") / "logs"
    gen_logs.generate(out, seed=42)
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


def test_gen_logs_default_size_over_50k(full_logs):
    total = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in full_logs.glob("*/*.log"))
    assert total >= 50_000


def test_gen_logs_subset_is_small_with_own_answers(tmp_path):
    ans = gen_logs.generate(tmp_path / "small", lines=gen_logs.SUBSET_LINES, seed=gen_logs.SUBSET_SEED)
    total = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in (tmp_path / "small").glob("*/*.log"))
    assert total == ans["_meta"]["total_lines"] and 1000 < total < 5000
    assert (tmp_path / "small" / "_answers.json").exists()
    assert set(ans) >= {key for key, _ in bench_codemode.QUESTION_ITEMS}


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
    importlib.reload(sdk)          # helper đọc DATA_ROOT một lần lúc import
    yield root
    monkeypatch.undo()
    importlib.reload(sdk)


def test_sdk_list_read_grep(sdk_root):
    assert sdk.list_files("**/*.log") == ["svc/a.log", "svc/b.log"]
    assert sdk.read_file("svc/a.log") == "one\ntwo ERROR\nthree\n"
    assert sdk.read_file(f"{sdk_root.as_posix()}/svc/a.log").startswith("one")  # đường dẫn tuyệt đối dưới root
    hits = sdk.grep("ERROR")
    assert [(h["file"], h["line_no"]) for h in hits] == [("svc/a.log", 2), ("svc/b.log", 1)]
    assert len(sdk.grep("ERROR", max_hits=1)) == 1
    assert [h["file"] for h in sdk.grep("ERROR", "svc/*.txt")] == ["svc/c.txt"]


def test_sdk_grep_reports_truncated(sdk_root):
    assert sdk.grep("ERROR").truncated is False              # đủ chỗ
    assert sdk.grep("ERROR", max_hits=2).truncated is False  # đúng bằng số khớp: chưa mất dòng nào
    cut = sdk.grep("ERROR", max_hits=1)
    assert len(cut) == 1 and cut.truncated is True


def test_sdk_count_is_not_capped(sdk_root):
    assert sdk.count("ERROR") == 2
    assert sdk.count("ERROR", "svc/*.txt") == 1
    assert sdk.count("nothing-matches") == 0


def test_sdk_count_full_dataset_beyond_max_hits(full_logs, monkeypatch):
    """grep dừng ở 1000 (và báo truncated); count trả đủ 2001 dòng ERROR payments của seed 42."""
    monkeypatch.setenv("DATA_ROOT", str(full_logs))
    importlib.reload(sdk)
    try:
        hits = sdk.grep(" ERROR payments ")
        assert len(hits) == 1000 and hits.truncated
        assert sdk.count(" ERROR payments ") == 2001
        truth = json.loads((full_logs / "_answers.json").read_text(encoding="utf-8"))
        assert truth["top_error_service"] == {"service": "payments", "count": 2001}
    finally:
        monkeypatch.undo()
        importlib.reload(sdk)


def test_sdk_missing_service_or_day_returns_empty(sdk_root):
    assert sdk.list_files("nope/*.log") == []
    assert sdk.grep("ERROR", "nope/2099-01-01.log") == []
    assert sdk.count("ERROR", "nope/*.log") == 0


def test_sdk_root_fixed_at_import(sdk_root, tmp_path, monkeypatch):
    """Đổi DATA_ROOT sau khi import không mở rộng phạm vi đọc của helper."""
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    with pytest.raises(PermissionError):
        sdk.read_file(str(tmp_path / "secret.txt"))
    assert sdk.list_files("**/*.log") == ["svc/a.log", "svc/b.log"]
    monkeypatch.setenv("DATA_ROOT", "/")
    with pytest.raises(PermissionError):
        sdk.read_file("/etc/hostname")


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
    assert r.flooded


@needs_docker
def test_sandbox_fork_bomb_hits_pids_limit(image):
    code = ("import os, time\nn = 0\ntry:\n    for _ in range(500):\n        if os.fork() == 0:\n"
            "            time.sleep(15)\n            os._exit(0)\n        n += 1\nexcept OSError:\n    print('BLOCKED', n)\n")
    r = run_python(code, SandboxConfig(pids_limit=32, timeout_s=20))
    assert r.stdout.startswith("BLOCKED") and int(r.stdout.split()[1]) < 32 and not r.timed_out


@needs_docker
def test_sandbox_tmp_is_capped_at_16mb(image):
    code = ("try:\n    with open('/tmp/big', 'wb') as f:\n        f.write(b'x' * (20 * 1024 * 1024))\n    print('WROTE')\n"
            "except OSError:\n    print('FULL')\nopen('/tmp/small', 'wb').write(b'x' * 1024)\nprint('SMALL OK')\n")
    r = run_python(code, SandboxConfig())
    assert r.stdout.splitlines() == ["FULL", "SMALL OK"]


@needs_docker
def test_sandbox_work_dir_is_read_only(image):
    r = run_python("try:\n    open('/work/x', 'w')\n    print('WROTE')\nexcept OSError:\n    print('RO')\n"
                   "try:\n    open('/work/main.py', 'a').write('#')\n    print('MODIFIED')\nexcept OSError:\n    print('RO')\n",
                   SandboxConfig())
    assert r.stdout.splitlines() == ["RO", "RO"]


@needs_docker
def test_sandbox_has_no_host_secrets(image, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "sk-host-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-host-openai")
    r = run_python("import os\nprint(os.environ.get('LLM_API_KEY'), os.environ.get('OPENAI_API_KEY'))\n"
                   "print(any('sk-host' in v for v in os.environ.values()))", SandboxConfig())
    assert r.stdout.splitlines() == ["None None", "False"]


@needs_docker
def test_sandbox_helper_blocks_symlink_out(image):
    """Symlink trong thư mục dữ liệu trỏ ra ngoài (tạo trong tmpfs của container) bị helper chặn."""
    code = ("import os\nos.makedirs('/tmp/d/svc')\nopen('/tmp/d/svc/ok.log', 'w').write('hi')\n"
            "os.symlink('/etc/passwd', '/tmp/d/svc/link.log')\nos.environ['DATA_ROOT'] = '/tmp/d'\nimport tools\n"
            "print(tools.list_files('**/*.log'))\n"
            "try:\n    tools.read_file('svc/link.log')\nexcept PermissionError:\n    print('DENIED')\n")
    assert run_python(code, SandboxConfig()).stdout.splitlines() == ["['svc/ok.log']", "DENIED"]


@needs_docker
def test_sandbox_helper_root_not_changeable_after_import(logs, image):
    cfg = SandboxConfig(mounts={str(logs): "/data"})
    code = ("import os, tools\nos.environ['DATA_ROOT'] = '/'\n"
            "try:\n    tools.read_file('etc/hostname')\n    print('READ')\nexcept PermissionError:\n    print('DENIED')\n"
            "except FileNotFoundError:\n    print('NOT FOUND UNDER /data')\n")
    assert run_python(code, cfg).stdout in ("DENIED", "NOT FOUND UNDER /data")  # không bao giờ đọc được ngoài /data
    code2 = ("import os, tools\nos.environ['DATA_ROOT'] = '/'\n"
             "try:\n    tools.read_file('/etc/hostname')\n    print('READ')\nexcept PermissionError:\n    print('DENIED')\n")
    assert run_python(code2, cfg).stdout == "DENIED"


@needs_docker
def test_sandbox_missing_service_or_day_is_empty(logs, image):
    cfg = SandboxConfig(mounts={str(logs): "/data"})
    code = ("import tools\nprint(tools.list_files('nope/*.log'), len(tools.grep('ERROR', 'nope/*.log')), "
            "tools.count('ERROR', 'payments/2099-01-01.log'))")
    assert run_python(code, cfg).stdout == "[] 0 0"


@needs_docker
def test_sandbox_stdlib_only(image):
    r = run_python("import pandas", SandboxConfig())
    assert r.exit_code != 0 and "ModuleNotFoundError" in r.stderr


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
    assert _strip_fences("Here is code:\n```python\nprint(1)\n```") == "print(1)"
    assert _strip_fences("Đây:\n```py\nprint(1)\n```\nHy vọng hữu ích.") == "print(1)"
    assert _strip_fences("```\nprint(2)\n```") == "print(2)"
    assert _strip_fences("a\n```python\nprint(1)\n```\nvà\n```python\nprint(2)\n```") == "print(1)"
    assert _strip_fences("```bash\nls\n```") == "```bash\nls\n```"      # không phải khối python: giữ nguyên
    assert _strip_fences("x = 1\nprint(x)") == "x = 1\nprint(x)"        # không có khối nào


def test_description_documents_limits():
    assert "Chỉ có thư viện chuẩn Python (không pandas/numpy" in plugin_mod.RUN_CODE_DESCRIPTION
    assert "tools.count" in plugin_mod.RUN_CODE_DESCRIPTION and "truncated" in plugin_mod.RUN_CODE_DESCRIPTION
    assert "KHÔNG dùng len(tools.grep" in plugin_mod.RUN_CODE_DESCRIPTION


@needs_docker
def test_codemode_plugin_strips_prose_before_fence(logs, image):
    assert CodeModePlugin(logs).run("Here is code:\n```python\nprint(1)\n```") == "1"


def test_codemode_missing_image_returns_hint_not_build(logs, monkeypatch):
    monkeypatch.setattr(plugin_mod, "docker_available", lambda: True)
    monkeypatch.setattr(plugin_mod, "image_exists", lambda image: False)
    monkeypatch.setattr(plugin_mod, "run_python", lambda *a, **k: pytest.fail("không được chạy khi thiếu image"))
    out = CodeModePlugin(logs).run("print(1)")
    assert out.startswith("ERROR: chưa có image") and "docker build -t bt-tuan7-sandbox:latest codemode" in out


def test_codemode_log_dir_with_comma_returns_error(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_mod, "docker_available", lambda: True)
    monkeypatch.setattr(plugin_mod, "image_exists", lambda image: True)
    d = tmp_path / "logs,2026"
    d.mkdir()
    out = CodeModePlugin(d).run("print(1)")
    assert out.startswith("ERROR: sandbox lỗi") and "dấu phẩy" in out


def _fake_result(**kw):
    base = dict(stdout="", stderr="", exit_code=0, timed_out=False, duration_s=0.1, truncated=False)
    return SandboxResult(**{**base, **kw})


@pytest.mark.parametrize("res, expect, absent", [
    (_fake_result(exit_code=137, flooded=True, truncated=True), "không phải hết bộ nhớ", "SIGKILL"),
    (_fake_result(exit_code=137), "SIGKILL, có thể hết bộ nhớ", "không phải hết bộ nhớ"),
])
def test_codemode_flood_is_not_reported_as_oom(logs, monkeypatch, res, expect, absent):
    monkeypatch.setattr(plugin_mod, "docker_available", lambda: True)
    monkeypatch.setattr(plugin_mod, "image_exists", lambda image: True)
    monkeypatch.setattr(plugin_mod, "run_python", lambda code, cfg: res)
    out = CodeModePlugin(logs).run("print(1)")
    assert expect in out and absent not in out


def test_docker_available_caches_success_only(monkeypatch):
    calls = []

    def fake_cli(args, timeout):
        calls.append(args)
        return subprocess.CompletedProcess(args, fake_cli.rc)

    monkeypatch.setattr(sandbox_mod, "_run_cli", fake_cli)
    sandbox_mod.reset_cache()
    fake_cli.rc = 0
    assert sandbox_mod.docker_available() and sandbox_mod.docker_available()
    assert len(calls) == 1                                   # lần 2 dùng cache
    sandbox_mod.reset_cache()
    calls.clear()
    fake_cli.rc = 1
    assert not sandbox_mod.docker_available() and not sandbox_mod.docker_available()
    assert len(calls) == 2                                   # thất bại không cache
    sandbox_mod.reset_cache()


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
def test_grade_top_error_service():
    truth = {"service": "payments", "count": 2001}
    g = lambda a: bench_codemode.grade("top_error_service", a, truth)  # noqa: E731
    assert g("payments có 2,001 dòng ERROR")
    assert g("payments: 2.001")
    assert not g("payments có 1999 dòng")
    assert not g("auth có 2001 dòng")
    # liệt kê nhiều service, không chỉ rõ service đứng đầu -> không chấp nhận
    assert not g("auth 433, gateway 402, orders 538, payments 2001")
    assert not g("auth có nhiều nhất: 433; payments: 2001")
    assert not g("Service nhiều ERROR nhất là auth với 2001 dòng, payments 433")
    # nêu nhiều service nhưng chỉ rõ service đứng đầu và đúng số -> chấp nhận
    assert g("payments có nhiều ERROR nhất với 2001 dòng (auth 433, gateway 402)")


def test_grade_top_error_codes():
    truth = {"codes": ["E1003", "E1001", "E3001"], "counts": {"E1003": 55, "E1001": 13, "E3001": 9}}
    g = lambda a: bench_codemode.grade("top_error_codes", a, truth)  # noqa: E731
    assert g("1. E1003 (55 lần)\n2. E1001 (13 lần)\n3. E3001 (9 lần)")
    assert g("E1003:55, E1001:13, E3001:9")
    assert not g("E1003:55, E1001:13")                       # thiếu mã
    assert not g("E1001:13, E1003:55, E3001:9")              # sai thứ tự
    assert not g("E1003, E1001, E3001")                      # thiếu số lượng
    assert not g("E1003:55, E1001:14, E3001:9")              # sai số lượng
    assert not g("E1003:55, E1001:13, E3001:9, E6001:7")     # thừa mã thứ 4
    assert bench_codemode.grade("top_error_codes", "E1003, E1001, E3001", {"codes": truth["codes"]})  # không có counts


def test_grade_pool_exhausted_first():
    truth = {"timestamp": "2026-10-19T14:55:08.012Z", "service": "payments"}
    g = lambda a: bench_codemode.grade("pool_exhausted_first", a, truth)  # noqa: E731
    assert g("payments, 2026-10-19T14:55:08.012Z")
    assert g("payments lúc 14:55:08 ngày 19/10/2026")
    assert not g("payments lúc 14:55:08")                    # thiếu ngày
    assert not g("payments, 2026-10-20 14:55:08")            # sai ngày
    assert not g("payments, 2026-10-19 14:55:09")            # sai giờ
    assert not g("orders, 2026-10-19 14:55:08")              # sai service


def test_grade_timeout_ids():
    ids = {"request_ids": ["req-aaaaaaaa", "req-bbbbbbbb"]}
    assert bench_codemode.grade("timeout_gateway_and_auth", "req-aaaaaaaa và req-bbbbbbbb", ids)
    assert not bench_codemode.grade("timeout_gateway_and_auth", "req-aaaaaaaa, req-bbbbbbbb, req-cccccccc", ids)


@pytest.mark.parametrize("msg, expect", [
    ("BadRequestError: This model's maximum context length is 1048576 tokens. However, you requested 1462480",
     bench_codemode.ST_CTX),
    ("APIError: context_length_exceeded", bench_codemode.ST_CTX),
    ("APIStatusError: Error code: 413 - Request Entity Too Large", bench_codemode.ST_PAYLOAD),
    ("APIError: payload too large", bench_codemode.ST_PAYLOAD),
    ("APITimeoutError: Request timed out.", bench_codemode.ST_OTHER),
    ("APIConnectionError: context deadline exceeded", bench_codemode.ST_OTHER),
    ("Dừng: vượt quá max_turns=25.", bench_codemode.ST_TURNS),
])
def test_classify_error(msg, expect):
    assert bench_codemode.classify_error(msg) == expect


_LOG = '2026-10-20T09:15:02.123Z INFO gateway request_id=req-0000abcd code=- msg="GET /healthz 200" latency_ms=5'


def test_raw_log_detected_by_content_tool_role():
    hist = [{"role": "system", "content": "s"}, {"role": "tool", "tool_call_id": "1", "content": "\n".join([_LOG] * 200)}]
    assert bench_codemode.raw_in_history(hist)


def test_raw_log_detected_in_prompt_mode_user_message():
    hist = [{"role": "user", "content": "Câu hỏi"},
            {"role": "user", "content": "[Kết quả tool read_log]\n" + "\n".join([_LOG] * 200)}]
    assert bench_codemode.raw_in_history(hist)


def test_raw_log_detection_ignores_short_summaries_and_questions():
    summary = [{"role": "tool", "tool_call_id": "1", "content": "payments 2001"},
               {"role": "user", "content": "[Kết quả tool run_code]\npayments 2001"},
               {"role": "assistant", "content": "\n".join([_LOG] * 200)}]       # assistant không phải tool result
    assert not bench_codemode.raw_in_history(summary)
    assert not bench_codemode.raw_in_history([{"role": "user", "content": "\n".join([_LOG] * 200)}])  # không phải kết quả tool
    few = [{"role": "tool", "tool_call_id": "1", "content": "\n".join([_LOG] * 19)}]
    assert not bench_codemode.raw_in_history(few)
    assert bench_codemode.raw_log_lines(few) == 19


def test_fmt_tools():
    f = bench_codemode.fmt_tools
    assert f(["list_logs", "read_log", "read_log", "read_log"]) == "list_logs → read_log×3"
    assert f(["run_code"]) == "run_code"
    assert f([]) == "(không gọi tool)"


def _scope(runs, total_lines=1744):
    return {"meta": {"logs": "x", "date": "2026-10-27", "seed": 42, "total_lines": total_lines,
                     "context_limit": 32000, "max_turns": 25}, "runs": [vars(r) for r in runs]}


def test_render_savings_only_when_both_correct():
    R = bench_codemode.Run
    n_ok = R("top_error_service", "native", prompt_tokens=100_000, correct=True, tools_called=["list_logs", "read_log"])
    c_ok = R("top_error_service", "codemode", prompt_tokens=10_000, correct=True, tools_called=["run_code"])
    n_bad = R("top_error_codes", "native", prompt_tokens=50_000, correct=False)
    c_ok2 = R("top_error_codes", "codemode", prompt_tokens=5_000, correct=True)
    n_ctx = R("pool_exhausted_first", "native", status=bench_codemode.ST_CTX, prompt_tokens=8_000, rejected_est=900_000,
              error_text="BadRequestError: maximum context length | 1048576")
    c_ok3 = R("pool_exhausted_first", "codemode", prompt_tokens=20_000, correct=True)
    scope = _scope([n_ok, c_ok, n_bad, c_ok2, n_ctx, c_ok3])
    sub = "\n".join(bench_codemode.render_scope("subset", scope, False))
    full = "\n".join(bench_codemode.render_scope("full", scope, False))
    assert "90.0%" in sub and "— (native sai)" in sub
    assert "cận dưới" not in sub                                 # tập nhỏ: không ước lượng
    assert "cận dưới" in full                                    # tập lớn: native bị từ chối -> cận dưới ước lượng
    assert "list_logs → read_log" in sub                         # cột tool đã gọi
    assert "maximum context length \\| 1048576" in sub           # lý do lỗi nguyên văn, đã escape '|'
    assert "vượt context (model)" in sub


@needs_docker
def test_bench_pipeline_offline_codemode_on_subset(tmp_path, image):
    out = tmp_path / "small"
    truth = gen_logs.generate(out, lines=gen_logs.SUBSET_LINES, seed=gen_logs.SUBSET_SEED)
    cfg = AgentConfig(max_turns=10)
    r = bench_codemode.run_one(cfg, out, "top_error_service", bench_codemode.QUESTIONS[0], "codemode",
                               truth["top_error_service"], offline=True)
    assert r.status == bench_codemode.ST_OK and r.correct and r.tools_called == ["run_code"]
    assert not r.raw_in_history and r.code_examples


@needs_docker
def test_reference_solutions_match_answers(logs, image):
    """Mỗi lời giải Code Mode tham chiếu, chạy trong sandbox thật, phải ra đáp án đúng -> chấm điểm đúng."""
    truth = json.loads((logs / "_answers.json").read_text(encoding="utf-8"))
    p = CodeModePlugin(logs)
    for key, _ in bench_codemode.QUESTION_ITEMS:
        out = p.run(bench_codemode.REFERENCE_CODE[key])
        assert bench_codemode.grade(key, out, truth[key]), (key, out)
