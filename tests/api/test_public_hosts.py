"""Guard localhost: mặc định chỉ nhận localhost; OPSAGENT_PUBLIC_HOSTS thêm host được phép."""

from fastapi.testclient import TestClient

from opsagent.api.app import create_app


def _get(host, monkeypatch, public=None):
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    if public is None:
        monkeypatch.delenv("OPSAGENT_PUBLIC_HOSTS", raising=False)
    else:
        monkeypatch.setenv("OPSAGENT_PUBLIC_HOSTS", public)
    with TestClient(create_app(), base_url=f"http://{host}") as c:
        return c.get("/login").status_code


def test_mac_dinh_chan_host_ngoai(monkeypatch):
    assert _get("172.197.248.78", monkeypatch) == 403


def test_localhost_van_duoc(monkeypatch):
    assert _get("localhost", monkeypatch) != 403


def test_public_hosts_cho_phep_host_duoc_khai(monkeypatch):
    assert _get("172.197.248.78", monkeypatch, public="172.197.248.78, demo.example.com") != 403


def test_public_hosts_khong_mo_host_khac(monkeypatch):
    assert _get("evil.example.com", monkeypatch, public="172.197.248.78") == 403
