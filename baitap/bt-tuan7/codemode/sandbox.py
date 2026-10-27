"""Chạy code Python trong Docker sandbox (Challenge B2). Spec: docs/tasks/B2-codemode.md"""
from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

IMAGE = "bt-tuan7-sandbox:latest"   # build từ codemode/Dockerfile

# Ngưỡng cứng đọc từ container: vượt là coi như output flood và kill, tránh ngốn RAM máy host.
_HARD_CAP_BYTES = 2_000_000


@dataclass
class SandboxConfig:
    image: str = IMAGE
    timeout_s: int = 30
    memory: str = "256m"
    cpus: str = "0.5"
    pids_limit: int = 64
    max_output_chars: int = 4000
    mounts: dict[str, str] = field(default_factory=dict)  # host_path -> container_path, luôn read-only


@dataclass
class SandboxResult:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    duration_s: float
    truncated: bool
    flooded: bool = False    # bị kill vì in quá nhiều (khác OOM, dù cũng có thể exit 137)


def _run_cli(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


_OK_TTL_S = 30.0
_ok_until: dict[str, float] = {}    # khóa -> thời điểm hết hạn của kết quả THÀNH CÔNG (thất bại không cache)


def _cached_ok(key: str, probe) -> bool:
    if _ok_until.get(key, 0.0) > time.monotonic():
        return True
    try:
        ok = probe()
    except (OSError, subprocess.SubprocessError):
        ok = False
    if ok:
        _ok_until[key] = time.monotonic() + _OK_TTL_S
    else:
        _ok_until.pop(key, None)
    return ok


def reset_cache() -> None:
    _ok_until.clear()


def docker_available() -> bool:
    """`docker info` chạy được -> True (kết quả thành công được nhớ ~30s để khỏi gọi `docker info` mỗi lần run)."""
    return _cached_ok("docker", lambda: _run_cli(["docker", "info"], timeout=15).returncode == 0)


def image_exists(image: str = IMAGE) -> bool:
    return _cached_ok(f"image:{image}",
                      lambda: _run_cli(["docker", "image", "inspect", image], timeout=15).returncode == 0)


def build_image(context_dir: str | Path = Path(__file__).parent, image: str = IMAGE) -> None:
    reset_cache()
    try:
        r = _run_cli(["docker", "build", "-t", image, str(context_dir)], timeout=900)
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"không chạy được docker build: {e}") from e
    if r.returncode != 0:
        raise RuntimeError(f"docker build lỗi (exit {r.returncode}):\n{(r.stderr or r.stdout)[-2000:]}")


def ensure_image(image: str = IMAGE) -> None:
    """Build image lần đầu nếu máy chưa có (chỉ khi là image mặc định của repo)."""
    if not image_exists(image):
        if image != IMAGE:
            raise RuntimeError(f"image '{image}' chưa có; hãy build/pull trước")
        build_image(image=image)


def _bind(host: str | Path, target: str) -> list[str]:
    # --mount thay vì -v: không bị nhầm dấu ':' trong đường dẫn Windows (C:\...), và lỗi nếu source không tồn tại.
    # Nhưng giá trị --mount tách theo dấu phẩy nên đường dẫn có ',' không mount được.
    src = Path(host).resolve()
    if "," in str(src):
        raise RuntimeError(f"đường dẫn có dấu phẩy, docker --mount không hỗ trợ: {src} (hãy chuyển thư mục log)")
    return ["--mount", f"type=bind,source={src},target={target},readonly"]


def _drain(stream, sink: bytearray, state: dict, on_flood) -> None:
    while chunk := stream.read(65536):
        if len(sink) < _HARD_CAP_BYTES:
            sink += chunk[: _HARD_CAP_BYTES - len(sink)]
        else:
            if not state["flood"]:
                state["flood"] = True
                on_flood()


def _cut(data: bytearray, limit: int) -> tuple[str, bool]:
    text = bytes(data).decode("utf-8", errors="replace")
    return (text[:limit], True) if len(text) > limit else (text, False)


def run_python(code: str, config: SandboxConfig) -> SandboxResult:
    """docker run --rm --network none --read-only --tmpfs /tmp --memory --cpus --pids-limit --user 1000
    -v host:container:ro ... python /work/main.py. Code ghi vào thư mục tạm mount ro.
    Hết timeout -> docker kill, timed_out=True. Cắt stdout ở max_output_chars, truncated=True."""
    name = f"bt7-sbx-{uuid.uuid4().hex[:12]}"
    with tempfile.TemporaryDirectory(prefix="bt7-code-", ignore_cleanup_errors=True) as work:
        (Path(work) / "main.py").write_text(code, encoding="utf-8", newline="\n")
        args = [
            "docker", "run", "--rm", "--name", name, "--pull", "never",
            "--network", "none", "--read-only", "--tmpfs", "/tmp:size=16m",
            "--memory", config.memory, "--memory-swap", config.memory,  # không swap: vượt RAM là bị OOM-kill
            "--cpus", config.cpus, "--pids-limit", str(config.pids_limit),
            "--user", "1000:1000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        ]
        for host, target in config.mounts.items():
            args += _bind(host, target)
        args += _bind(work, "/work")
        args += [config.image, "python", "/work/main.py"]

        out, err = bytearray(), bytearray()
        state = {"flood": False}

        def kill() -> None:
            try:
                _run_cli(["docker", "kill", name], timeout=15)
            except (OSError, subprocess.SubprocessError):
                pass

        t0 = time.monotonic()
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        except OSError as e:
            raise RuntimeError(f"không chạy được docker: {e}") from e
        threads = [threading.Thread(target=_drain, args=(proc.stdout, out, state, kill), daemon=True),
                   threading.Thread(target=_drain, args=(proc.stderr, err, state, kill), daemon=True)]
        for t in threads:
            t.start()
        timed_out = False
        try:
            proc.wait(timeout=config.timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for t in threads:
            t.join(timeout=5)
        duration = time.monotonic() - t0

    stdout, cut_out = _cut(out, config.max_output_chars)
    stderr, cut_err = _cut(err, config.max_output_chars)
    return SandboxResult(
        stdout=stdout.rstrip("\n"),
        stderr=stderr.rstrip("\n"),
        exit_code=124 if timed_out else (proc.returncode if proc.returncode is not None else -1),
        timed_out=timed_out,
        duration_s=duration,
        truncated=cut_out or cut_err or state["flood"],
        flooded=state["flood"],
    )
