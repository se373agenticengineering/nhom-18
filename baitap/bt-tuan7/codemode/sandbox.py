"""Chạy code Python trong Docker sandbox (Challenge B2). Spec: docs/tasks/B2-codemode.md"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

IMAGE = "bt-tuan7-sandbox:latest"   # build từ codemode/Dockerfile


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


def docker_available() -> bool:
    """`docker info` chạy được -> True."""
    raise NotImplementedError


def build_image(context_dir: str | Path = Path(__file__).parent) -> None:
    raise NotImplementedError


def run_python(code: str, config: SandboxConfig) -> SandboxResult:
    """docker run --rm --network none --read-only --tmpfs /tmp --memory --cpus --pids-limit --user 1000
    -v host:container:ro ... python /work/main.py. Code ghi vào thư mục tạm mount ro.
    Hết timeout -> docker kill, timed_out=True. Cắt stdout ở max_output_chars, truncated=True."""
    raise NotImplementedError
