"""Fixture chung: ghi audit tập trung vào thư mục tạm, không làm bẩn audit/ của repo khi chạy test."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_audit_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(tmp_path / "audit_central"))
    yield
