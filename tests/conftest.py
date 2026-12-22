"""Fixture chung: cô lập test khỏi `.env`, cấu hình cloud và LLM thật; ghi audit tập trung vào thư mục tạm."""

from __future__ import annotations

import os

import pytest

# `core/llm.py` gọi `load_dotenv()` lúc import. Tắt hẳn trước khi import opsagent để test không đọc `.env` thật
# (key, giá LLM, provider). Phải làm ở mức module vì fixture chạy sau khi module đã được import.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ.setdefault("OPSAGENT_WARMUP_RAG", "0")  # test không làm nóng retriever thật
os.environ.setdefault("OPSAGENT_USAGE_LOG", "0")  # test không ghi nhật ký usage vào traces/ thật
import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *args, **kwargs: False  # type: ignore[assignment]

_LLM_ENV_PREFIXES = ("LLM_", "OPENAI_", "ANTHROPIC_", "LOCAL_LLM_")


@pytest.fixture(autouse=True)
def _isolate_cloud_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Giữ unit test chạy SQLite/Chroma cục bộ ngay cả khi `.env` bật `OPSAGENT_USE_CLOUD_DB=1`."""
    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "0")
    monkeypatch.setenv("OPSAGENT_VECTOR_BACKEND", "auto")
    monkeypatch.setenv("OPSAGENT_OBJECT_BACKEND", "auto")


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Xoá mọi cấu hình LLM của máy dev (`LLM_*`, `LLM_PRICE_*`, key) để test tất định và không gọi LLM thật."""
    for name in list(os.environ):
        if name.startswith(_LLM_ENV_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("UC01_LLM", raising=False)
    # Chỉ conftest cho phép provider `fake`; app thật từ chối nếu thiếu biến này.
    monkeypatch.setenv("OPSAGENT_ALLOW_FAKE_LLM", "1")


@pytest.fixture(autouse=True)
def _default_app_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """App cần LLM để khởi động: test dựng app không truyền LLM nhận LLM giả theo luật từ khoá.

    Test về khởi động dùng `monkeypatch.setattr(llm_startup, "create_llm", llm_startup.create_llm_from_env)`.
    """
    from opsagent.assistant import llm_startup
    from tests.support.rule_llm import RuleBasedDemoLLM

    monkeypatch.setattr(llm_startup, "create_llm", lambda: RuleBasedDemoLLM())


@pytest.fixture(autouse=True)
def _isolated_audit_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit_central"))
    yield
