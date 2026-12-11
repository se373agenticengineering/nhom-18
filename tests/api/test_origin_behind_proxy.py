"""Sau reverse proxy HTTPS: Origin https phải được chấp nhận khi X-Forwarded-Proto=https."""

from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from opsagent.api.app import create_app


def test_https_origin_accepted_behind_proxy(monkeypatch):
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78.nip.io")
    app = ProxyHeadersMiddleware(create_app(), trusted_hosts="*")
    with TestClient(app, base_url="http://172.197.248.78.nip.io") as c:
        r = c.post(
            "/api/login",
            json={"code": "quantri", "password": "sai"},
            headers={"Origin": "https://172.197.248.78.nip.io", "X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 401
        assert "Origin" not in r.text


def test_mismatched_origin_still_rejected(monkeypatch):
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", "172.197.248.78.nip.io")
    app = ProxyHeadersMiddleware(create_app(), trusted_hosts="*")
    with TestClient(app, base_url="http://172.197.248.78.nip.io") as c:
        r = c.post(
            "/api/login",
            json={"code": "quantri", "password": "sai"},
            headers={"Origin": "https://evil.example", "X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 403
