"""Fixture chung: cô lập test khỏi cấu hình cloud trong `.env` và ghi audit tập trung vào thư mục tạm."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_cloud_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Giữ unit test chạy SQLite/Chroma cục bộ ngay cả khi `.env` bật `OPSAGENT_USE_CLOUD_DB=1`."""
    monkeypatch.setenv("OPSAGENT_USE_CLOUD_DB", "0")
    monkeypatch.setenv("OPSAGENT_VECTOR_BACKEND", "auto")
    monkeypatch.setenv("OPSAGENT_OBJECT_BACKEND", "auto")
    # `.env` của máy dev có thể bật LLM thật; unit test phải tất định nên mặc định tắt (test cần thì tự bật).
    monkeypatch.setenv("OPSAGENT_LIVE_LLM", "0")


@pytest.fixture(autouse=True)
def _isolated_audit_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit_central"))
    yield
