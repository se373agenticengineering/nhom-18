"""Route tĩnh không nhận tham số query: không đổi được tệp đọc hay MIME type."""

from fastapi.testclient import TestClient

from opsagent.api.app import create_app


def test_asset_ignores_query_file_and_media():
    with TestClient(create_app(), base_url="http://localhost") as c:
        r = c.get("/web/app.css", params={"_name": "../../pyproject.toml", "_media": "text/html"})
        assert r.status_code == 200
        assert "[project]" not in r.text
        assert r.headers["content-type"].startswith("text/css")


def test_page_ignores_query_file():
    with TestClient(create_app(), base_url="http://localhost") as c:
        r = c.get("/login", params={"_name": "../../pyproject.toml"})
        assert r.status_code == 200
        assert "[project]" not in r.text


def test_favicon_returns_svg():
    with TestClient(create_app(), base_url="http://localhost") as c:
        r = c.get("/favicon.ico")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
