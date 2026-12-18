"""Khởi tạo LLM cho app: kiểm tra cấu hình, gọi thử một lượt, thử lại nền khi lỗi tạm thời.

Dùng chung cho web (`api/app.py`), API run (`api/runs_app.py`) và Telegram bot.

- Thiếu provider/key, hoặc lượt gọi thử bị từ chối xác thực (401/403), không có model (404)
  hay yêu cầu sai (400/422): dừng khởi động
  (`LLMConfigError`, thông báo tiếng Việt, không in key và không chép nguyên văn lỗi của nhà cung cấp).
- Lỗi tạm thời (mạng, timeout, 429, 5xx): app vẫn chạy, trợ lý ở trạng thái "chưa sẵn sàng" và một luồng nền
  thử lại mỗi 60 giây. Luồng này dừng khi tắt server.
- Kiểm tra chạy trong `lifespan`, không chạy lúc import. LLM truyền sẵn (test) thì bỏ qua lượt gọi thử.
- Provider `fake` chỉ được chấp nhận khi `OPSAGENT_ALLOW_FAKE_LLM=1` (chỉ `tests/conftest.py` đặt biến này).
"""

from __future__ import annotations

import importlib
import logging
import os
import threading
from typing import Any

from opsagent.core.llm import BaseLLMClient, get_llm
from opsagent.core.schemas import Message

log = logging.getLogger(__name__)

RETRY_SECONDS = 60.0
# Lượt gọi thử lúc khởi động không được giữ app quá lâu khi mạng treo; quá hạn thì coi là lỗi tạm thời.
PROBE_DEADLINE_SECONDS = 15.0
NOT_READY_MESSAGE = "Trợ lý tạm thời chưa sẵn sàng. Các trang khác vẫn dùng bình thường; hãy thử lại sau ít phút."

# Provider không gọi dịch vụ ngoài nên khỏi gọi thử.
_OFFLINE_PROVIDERS = frozenset({"fake", "demo", "mock"})
_HARD_STATUS = frozenset({400, 401, 403, 404, 422})
_PROBE_PROMPT = "Reply with the single word: ok"


class LLMConfigError(RuntimeError):
    """Cấu hình LLM thiếu hoặc bị từ chối: app không được khởi động. Thông điệp là tiếng Việt, không chứa key."""


def _first_env(*names: str) -> str:
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def create_llm_from_env() -> BaseLLMClient:
    """Dựng LLM từ biến môi trường; thiếu cấu hình thì ném `LLMConfigError` (chưa gọi mạng)."""
    provider = _first_env("LLM_PROVIDER").lower()
    if not provider:
        raise LLMConfigError(
            "Chưa cấu hình LLM: thiếu biến LLM_PROVIDER (anthropic, openai, gemini, groq, dashscope hoặc local) "
            "và LLM_API_KEY trong .env."
        )
    if provider in ("fake", "mock"):
        if os.getenv("OPSAGENT_ALLOW_FAKE_LLM") != "1":
            raise LLMConfigError(
                "Provider 'fake' chỉ dùng trong test (cần OPSAGENT_ALLOW_FAKE_LLM=1). "
                "Hãy đặt LLM_PROVIDER thật và LLM_API_KEY."
            )
        return get_llm()
    api_key = ""
    if provider != "local":
        extra = {"anthropic": ("ANTHROPIC_API_KEY",), "claude": ("ANTHROPIC_API_KEY",), "openai": ("OPENAI_API_KEY",)}
        api_key = _first_env("LLM_API_KEY", *extra.get(provider, ()))
        if not api_key:
            raise LLMConfigError(f"Chưa cấu hình LLM: thiếu LLM_API_KEY cho provider '{provider}'.")
    try:
        return get_llm(provider=provider, api_key=api_key or None)
    except Exception as exc:  # noqa: BLE001 - chỉ nêu loại lỗi, không chép nội dung (có thể chứa key)
        raise LLMConfigError(
            f"Không khởi tạo được LLM provider '{provider}' ({type(exc).__name__}). Kiểm tra LLM_PROVIDER, "
            "LLM_MODEL, LLM_BASE_URL và LLM_API_KEY."
        ) from exc


# Hàm app gọi để dựng LLM. `tests/conftest.py` thay bằng LLM giả; test về khởi động trả lại `create_llm_from_env`.
create_llm = create_llm_from_env


def _sdk_error_types(*names: str) -> tuple[type[BaseException], ...]:
    found: list[type[BaseException]] = []
    for module_name in ("openai", "anthropic"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for name in names:
            cls = getattr(module, name, None)
            if isinstance(cls, type):
                found.append(cls)
    return tuple(found)


def classify_probe_error(exc: BaseException) -> str:
    """`"hard"` (xác thực, quyền, không có model, yêu cầu sai cấu hình: 400/422) hoặc `"soft"`
    (mạng, timeout, 429, 5xx và các lỗi còn lại)."""
    hard_types = _sdk_error_types(
        "AuthenticationError", "PermissionDeniedError", "NotFoundError", "BadRequestError", "UnprocessableEntityError"
    )
    if hard_types and isinstance(exc, hard_types):
        return "hard"
    soft_types = _sdk_error_types("APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError")
    if soft_types and isinstance(exc, soft_types):
        return "soft"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status in _HARD_STATUS:
        return "hard"
    return "soft"


def _describe(exc: BaseException) -> str:
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__}" + (f" (HTTP {status})" if isinstance(status, int) else "")


def probe_llm(llm: BaseLLMClient) -> None:
    """Một lượt gọi rất nhỏ để kiểm tra key và model; lỗi thì ném nguyên ngoại lệ của SDK."""
    llm.generate([Message(role="user", content=_PROBE_PROMPT)])


class LLMStartup:
    """Giữ LLM của app và trạng thái sẵn sàng của trợ lý."""

    def __init__(
        self,
        llm: BaseLLMClient | None = None,
        *,
        config_error: LLMConfigError | None = None,
        probe: bool = True,
        retry_seconds: float = RETRY_SECONDS,
    ) -> None:
        self.llm = llm
        self.config_error = config_error
        self._probe = probe and llm is not None
        self._retry_seconds = retry_seconds
        self._ready = llm is not None and not self._probe and config_error is None
        self._reason = "" if self._ready else (str(config_error) if config_error else "Chưa kiểm tra LLM.")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @classmethod
    def resolve(cls, injected: BaseLLMClient | None = None, *, retry_seconds: float = RETRY_SECONDS) -> LLMStartup:
        """LLM truyền sẵn thì dùng luôn, không gọi thử; không thì dựng từ môi trường qua `create_llm`."""
        if injected is not None:
            return cls(injected, probe=False, retry_seconds=retry_seconds)
        try:
            llm = create_llm()
        except LLMConfigError as exc:
            return cls(None, config_error=exc, retry_seconds=retry_seconds)
        probe = getattr(llm, "provider", "") not in _OFFLINE_PROVIDERS
        return cls(llm, probe=probe, retry_seconds=retry_seconds)

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def reason(self) -> str:
        return self._reason

    def status(self) -> dict[str, Any]:
        return {"ready": self._ready, "message": "" if self._ready else NOT_READY_MESSAGE}

    def start(self) -> None:
        """Gọi trong `lifespan`: dừng khởi động nếu hard error, còn lỗi tạm thời thì thử lại nền."""
        if self.config_error is not None:
            raise self.config_error
        if not self._probe:
            self._ready = True
            return
        try:
            self._probe_with_deadline()
        except Exception as exc:  # noqa: BLE001
            if classify_probe_error(exc) == "hard":
                log.error("LLM bị từ chối khi gọi thử: %s", _describe(exc))
                raise LLMConfigError(
                    f"LLM từ chối lượt gọi thử ({_describe(exc)}). Kiểm tra LLM_API_KEY và LLM_MODEL trong .env."
                ) from None
            self._set_not_ready(exc)
            self._start_retry_thread()
            return
        self._set_ready()

    def _probe_with_deadline(self) -> None:
        """Gọi thử ở luồng phụ, chờ tối đa `PROBE_DEADLINE_SECONDS`; lỗi của lượt gọi được ném lại nguyên vẹn."""
        outcome: list[BaseException | None] = []

        def work() -> None:
            try:
                probe_llm(self.llm)  # type: ignore[arg-type]
                outcome.append(None)
            except Exception as exc:  # noqa: BLE001 - chuyển về luồng chính để phân loại
                outcome.append(exc)

        thread = threading.Thread(target=work, name="llm-probe", daemon=True)
        thread.start()
        thread.join(PROBE_DEADLINE_SECONDS)
        if not outcome:
            raise TimeoutError("LLM probe deadline")
        if outcome[0] is not None:
            raise outcome[0]

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._thread = None

    def _set_ready(self) -> None:
        with self._lock:
            self._ready = True
            self._reason = ""

    def _set_not_ready(self, exc: BaseException) -> None:
        with self._lock:
            self._ready = False
            self._reason = _describe(exc)
        log.warning("LLM chưa sẵn sàng (%s); thử lại sau %.0f giây.", _describe(exc), self._retry_seconds)

    def _start_retry_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._retry_loop, name="llm-probe-retry", daemon=True)
        self._thread.start()

    def _retry_loop(self) -> None:
        while not self._stop.wait(self._retry_seconds):
            try:
                probe_llm(self.llm)  # type: ignore[arg-type]
            except Exception as exc:  # noqa: BLE001 - lỗi xác thực giữa chừng cũng chỉ đánh dấu chưa sẵn sàng
                self._set_not_ready(exc)
                continue
            self._set_ready()
            log.info("LLM đã sẵn sàng trở lại.")
            return
