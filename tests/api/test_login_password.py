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


def test_public_host_without_configured_password_refuses_default(monkeypatch):
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.delenv("OPSAGENT_DEMO_PASSWORD", raising=False)
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78")
    with TestClient(create_app(), base_url="http://172.197.248.78") as c:
        assert c.post("/api/login", json={"code": "quantri", "password": "gomoc"}).status_code == 401


def test_wrong_password_is_rate_limited(monkeypatch):
    from opsagent.api import app as app_module

    app_module._LOGIN_FAILURES.clear()
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78")
    monkeypatch.setenv("OPSAGENT_DEMO_PASSWORD", "mat-khau-thu")
    with TestClient(create_app(), base_url="http://172.197.248.78") as c:
        codes = [c.post("/api/login", json={"code": "ketoan", "password": "sai"}).status_code for _ in range(6)]
        assert codes[:5] == [401] * 5 and codes[5] == 429
    app_module._LOGIN_FAILURES.clear()


def test_spoofed_localhost_host_through_proxy_needs_password(monkeypatch):
    # Sau Caddy chế độ `:80`, người ngoài tự đặt `Host: localhost`; request qua proxy luôn có X-Forwarded-For.
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78")
    monkeypatch.setenv("OPSAGENT_DEMO_PASSWORD", "mat-khau-thu")
    with TestClient(create_app(), base_url="http://localhost") as c:
        r = c.post("/api/login", json={"code": "giamdoc"}, headers={"X-Forwarded-For": "203.0.113.5"})
        assert r.status_code == 401


def test_demo_autofill_is_only_available_with_default_password_on_direct_localhost(tmp_path, monkeypatch):
    monkeypatch.setenv("OPSAGENT_DEMO_PASSWORD", "gomoc")
    app = create_app(tmp_path / "workflow", db_dir=tmp_path, schedule_factory=lambda _: None, enable_scheduler=False)
    with TestClient(app, base_url="http://localhost") as client:
        local = client.get("/api/login/accounts")
        assert local.status_code == 200
        assert local.headers["cache-control"] == "no-store"
        assert next(card for card in local.json() if card["code"] == "nhansu")["demo_password"] == "gomoc"

        proxied = client.get("/api/login/accounts", headers={"X-Forwarded-For": "203.0.113.5"})
        assert proxied.status_code == 200
        assert all("demo_password" not in card for card in proxied.json())

        monkeypatch.setenv("OPSAGENT_DEMO_PASSWORD", "custom-demo-password")
        custom = client.get("/api/login/accounts")
        assert custom.status_code == 200
        assert all("demo_password" not in card for card in custom.json())
        assert "custom-demo-password" not in custom.text
