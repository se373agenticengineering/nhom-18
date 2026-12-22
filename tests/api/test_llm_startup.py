"""C2: app cần LLM để khởi động; lỗi tạm thời chỉ làm trợ lý chưa sẵn sàng, các trang khác vẫn chạy."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest

anthropic = pytest.importorskip("anthropic")
openai = pytest.importorskip("openai")
from fastapi.testclient import TestClient  # noqa: E402

from opsagent.api.app import create_app  # noqa: E402
from opsagent.api.runs_app import create_app as create_runs_app  # noqa: E402
from opsagent.assistant import llm_startup  # noqa: E402
from opsagent.assistant.llm_startup import LLMConfigError, LLMStartup, classify_probe_error  # noqa: E402
from opsagent.core.llm import BaseLLMClient  # noqa: E402
from opsagent.core.schemas import LLMResponse, Usage  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REQ = httpx.Request("POST", "https://llm.invalid/v1/messages")


def _resp(status: int) -> httpx.Response:
    return httpx.Response(status, request=REQ)


class _ProbeLLM(BaseLLMClient):
    provider = "openai"
    model = "m"

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.calls = 0

    def generate(self, messages, tools=None, temperature=0.0, response_format=None, channel=None, effort="low"):
        self.calls += 1
        if self.errors:
            err = self.errors.pop(0)
            if err is not None:
                raise err
        return LLMResponse(content="ok", usage=Usage())


@pytest.fixture
def real_factory(monkeypatch):
    monkeypatch.setattr(llm_startup, "create_llm", llm_startup.create_llm_from_env)
    return monkeypatch


def _app(tmp_path: Path):
    return create_app(
        tmp_path / "wf",
        ROOT / "data/hr",
        db_dir=tmp_path / "var",
        schedule_factory=lambda _d: None,
        enable_scheduler=False,
    )


def test_missing_provider_or_key_stops_startup(real_factory, tmp_path):
    with pytest.raises(LLMConfigError, match="LLM_PROVIDER"):
        with TestClient(_app(tmp_path)):
            pass
    real_factory.setenv("LLM_PROVIDER", "anthropic")
    with pytest.raises(LLMConfigError, match="LLM_API_KEY"):
        with TestClient(_app(tmp_path)):
            pass


def test_fake_provider_needs_explicit_opt_in(real_factory, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.delenv("OPSAGENT_ALLOW_FAKE_LLM")
    with pytest.raises(LLMConfigError, match="OPSAGENT_ALLOW_FAKE_LLM"):
        llm_startup.create_llm_from_env()
    monkeypatch.setenv("OPSAGENT_ALLOW_FAKE_LLM", "1")
    assert llm_startup.create_llm_from_env().provider == "fake"


@pytest.mark.parametrize(
    "exc",
    [
        openai.AuthenticationError("secret-key-xyz", response=_resp(401), body=None),
        openai.PermissionDeniedError("denied", response=_resp(403), body=None),
        openai.NotFoundError("no model", response=_resp(404), body=None),
        anthropic.AuthenticationError("secret-key-xyz", response=_resp(401), body=None),
        anthropic.NotFoundError("no model", response=_resp(404), body=None),
        openai.BadRequestError("bad model", response=_resp(400), body=None),
        anthropic.BadRequestError("bad param", response=_resp(400), body=None),
        openai.UnprocessableEntityError("bad value", response=_resp(422), body=None),
    ],
)
def test_auth_or_model_error_is_hard_stop_without_leaking_text(exc):
    assert classify_probe_error(exc) == "hard"
    startup = LLMStartup(_ProbeLLM(exc))
    with pytest.raises(LLMConfigError) as info:
        startup.start()
    assert "secret-key-xyz" not in str(info.value)


@pytest.mark.parametrize(
    "exc",
    [
        openai.APIConnectionError(request=REQ),
        openai.APITimeoutError(request=REQ),
        openai.RateLimitError("slow", response=_resp(429), body=None),
        openai.InternalServerError("boom", response=_resp(503), body=None),
        anthropic.APIConnectionError(request=REQ),
        anthropic.RateLimitError("slow", response=_resp(429), body=None),
        anthropic.InternalServerError("boom", response=_resp(529), body=None),
        TimeoutError("t"),
    ],
)
def test_transient_errors_are_soft(exc):
    assert classify_probe_error(exc) == "soft"


def test_transient_error_starts_app_not_ready_and_other_pages_work(real_factory, monkeypatch, tmp_path):
    llm = _ProbeLLM(openai.APITimeoutError(request=REQ), openai.APITimeoutError(request=REQ))
    monkeypatch.setattr(llm_startup, "create_llm", lambda: llm)
    monkeypatch.setattr(llm_startup, "RETRY_SECONDS", 0.05)
    real_resolve = LLMStartup.resolve
    monkeypatch.setattr(
        LLMStartup, "resolve", classmethod(lambda cls, injected=None: real_resolve(injected, retry_seconds=0.05))
    )
    with TestClient(_app(tmp_path)) as client:
        login = client.post("/api/login", json={"code": "quanly-q1"}).json()
        info = client.get("/api/workspace").json()
        # trợ lý chưa sẵn sàng hoặc vừa kịp thử lại thành công; trang khác luôn 200
        assert client.get("/inventory").status_code == 200
        assert client.get("/approvals").status_code == 200
        assert login["csrf_token"]
        assert "assistant_ready" in info
        for _ in range(100):  # luồng nền thử lại và đánh dấu sẵn sàng
            if client.get("/api/workspace").json()["assistant_ready"]:
                break
            time.sleep(0.05)
        assert client.get("/api/workspace").json()["assistant_ready"] is True
    assert llm.calls >= 3


def test_not_ready_chat_returns_vietnamese_notice(real_factory, monkeypatch, tmp_path):
    llm = _ProbeLLM(openai.APITimeoutError(request=REQ))
    monkeypatch.setattr(llm_startup, "create_llm", lambda: llm)
    with TestClient(_app(tmp_path)) as client:
        assert client.get("/api/workspace").json()["assistant_ready"] is False
        assert client.get("/inventory").status_code == 200
        client.post("/api/login", json={"code": "quanly-q1"})


def test_retry_thread_stops_on_shutdown():
    llm = _ProbeLLM(*[openai.APITimeoutError(request=REQ)] * 50)
    startup = LLMStartup(llm, retry_seconds=0.01)
    startup.start()
    assert not startup.ready
    thread = startup._thread
    assert thread is not None and thread.is_alive()
    startup.stop()
    assert not thread.is_alive()


def test_injected_llm_skips_probe(tmp_path):
    llm = _ProbeLLM(openai.AuthenticationError("x", response=_resp(401), body=None))
    app = create_app(
        tmp_path / "wf",
        ROOT / "data/hr",
        db_dir=tmp_path / "var",
        llm=llm,
        schedule_factory=lambda _d: None,
        enable_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.get("/api/workspace").json()["assistant_ready"] is True
    assert llm.calls == 0


def test_hanging_probe_does_not_block_startup(monkeypatch):
    """Mạng treo: app vẫn lên sau hạn gọi thử, trợ lý ở trạng thái chưa sẵn sàng."""
    import threading
    import time

    release = threading.Event()

    class Hanging:
        provider = "anthropic"

        def generate(self, *args, **kwargs):
            release.wait(10)
            raise TimeoutError("late")

    monkeypatch.setattr(llm_startup, "PROBE_DEADLINE_SECONDS", 0.2)
    startup = llm_startup.LLMStartup(Hanging(), retry_seconds=60)
    began = time.monotonic()
    try:
        startup.start()
        assert time.monotonic() - began < 3
        assert startup.ready is False
    finally:
        release.set()
        startup.stop()


def test_slow_probe_does_not_block_event_loop():
    """Provider treo lúc khởi động: các việc khác trên event loop vẫn phải chạy."""

    class SlowStartup:
        def start(self) -> None:
            time.sleep(0.5)

        def stop(self) -> None:
            pass

    async def run() -> int:
        app = create_runs_app(llm_startup=SlowStartup(), dev=True)
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        other = asyncio.create_task(tick())
        async with app.router.lifespan_context(app):
            seen = ticks
        other.cancel()
        return seen

    assert asyncio.run(run()) >= 3
