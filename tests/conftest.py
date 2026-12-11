"""Cô lập môi trường test khỏi cấu hình cloud cục bộ trong `.env`."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_cloud_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Giữ unit test chạy SQLite/Chroma cục bộ ngay cả khi `.env` bật `OPSAGENT_USE_CLOUD_DB=1`."""
    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "0")
    monkeypatch.setenv("OPSAGENT_VECTOR_BACKEND", "auto")
    monkeypatch.setenv("OPSAGENT_OBJECT_BACKEND", "auto")
