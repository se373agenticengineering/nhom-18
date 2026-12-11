"""Đăng nhập: host công khai bắt buộc mật khẩu; localhost vẫn cho chọn nhanh không mật khẩu."""

from fastapi.testclient import TestClient

from opsagent.api.app import create_app


def _login(monkeypatch, base_url, body):
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78")
    monkeypatch.setenv("OPSAGENT_DEMO_PASSWORD", "mat-khau-thu")
    with TestClient(create_app(), base_url=base_url) as c:
        return c.post("/api/login", json=body).status_code


def test_public_host_quick_login_without_password_is_refused(monkeypatch):
    assert _login(monkeypatch, "http://172.197.248.78", {"code": "quantri"}) == 401


def test_public_host_wrong_password_is_refused(monkeypatch):
    assert _login(monkeypatch, "http://172.197.248.78", {"code": "quantri", "password": "sai"}) == 401


def test_public_host_right_password_is_accepted(monkeypatch):
    assert _login(monkeypatch, "http://172.197.248.78", {"code": "quantri", "password": "mat-khau-thu"}) == 200


def test_localhost_quick_login_still_works(monkeypatch):
    assert _login(monkeypatch, "http://localhost", {"code": "quantri"}) == 200
