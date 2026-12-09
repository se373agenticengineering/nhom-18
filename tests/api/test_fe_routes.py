"""HTTP & security tests cho các trang Web FE mới (`fix_fe.md`)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from opsagent.api.app import DEMO_CODES, create_app
from scripts.seed import seed

ROOT = Path(__file__).resolve().parents[2]


class _FakeWorkflow:
    def __init__(self, *_a, **_kw) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeSchedule:
    def list_jobs(self, _ident):
        return []


def test_fe_pages_served_without_innerhtml(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
    )
    with TestClient(app) as client:
        for route in ("/", "/invoices", "/sop", "/jobs", "/agents", "/evals", "/audit"):
            resp = client.get(route)
            assert resp.status_code == 200, route
            assert "innerHTML" not in resp.text, route
            assert "/web/shared.js" in resp.text, route
        assert client.get("/web/shared.css").status_code == 200
        assert client.get("/web/shared.js").status_code == 200


def test_demo_codes_and_invoice_rbac(tmp_path: Path, monkeypatch) -> None:
    assert {"ketoan", "ketoantruong", "quantri"} <= set(DEMO_CODES)
    monkeypatch.chdir(tmp_path)
    seed(output=tmp_path / "var")

    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
    )
    with TestClient(app) as client:
        # Không đăng nhập -> 401
        assert client.get("/api/invoices/samples").status_code == 401

        # nhanvien-012 (ops/staff) bị chặn 403 khi đối chiếu hoá đơn
        r_ops = client.post("/api/login", json={"code": "nhanvien-012"})
        assert r_ops.status_code == 200
        csrf_ops = r_ops.json()["csrf_token"]
        denied = client.post(
            "/api/invoices/reconcile",
            headers={"X-CSRF-Token": csrf_ops},
            data={"sample_name": "inv_001_happy_standard.pdf"},
        )
        assert denied.status_code == 403

        # ketoan (emp_005) đăng nhập được và lấy danh sách mẫu
        r_fin = client.post("/api/login", json={"code": "ketoan"})
        assert r_fin.status_code == 200
        assert r_fin.json()["identity"]["department"] == "finance"
        assert client.get("/api/invoices/samples").status_code == 200
