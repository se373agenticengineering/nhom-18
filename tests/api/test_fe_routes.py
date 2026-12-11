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
        for route in ("/hr", "/invoices", "/sop", "/jobs", "/agents", "/evals", "/audit"):
            resp = client.get(route)
            assert resp.status_code == 200, route
            assert "innerHTML" not in resp.text, route
            assert "/web/shared.js" in resp.text, route
        # Gỗ Mộc Workspace: "/" chuyển sang Tổng quan; trang mới dùng khung web/app.js
        for route in ("/", "/home", "/login", "/inventory", "/assistant"):
            resp = client.get(route)
            assert resp.status_code == 200, route
            assert "innerHTML" not in resp.text, route
            assert "/web/app.js" in resp.text, route
        assert client.get("/web/app.css").status_code == 200
        assert client.get("/web/app.js").status_code == 200
        assert client.get("/web/shared.css").status_code == 200
        shared_js = client.get("/web/shared.js")
        assert shared_js.status_code == 200
        for code in DEMO_CODES:
            assert f'"{code}"' in shared_js.text, f"shared.js thiếu mã demo {code}"

        # Kiểm tra các thành phần chi tiết của FE-02..FE-06
        inv_html = client.get("/invoices").text
        assert "Số học hợp lệ" in inv_html and "TK Nợ" in inv_html and "kind=payment_request" in inv_html
        jobs_html = client.get("/jobs").text
        assert "job-create-denied" in jobs_html and "kind=scheduled_job" in jobs_html
        audit_html = client.get("/audit").text
        assert "a-only-deny" in audit_html and "a-limit" in audit_html and "<th>Hash</th>" in audit_html
        sop_html = client.get("/sop").text
        assert "cite-ref" in sop_html and "superseded" in sop_html

        # Cổng 8001 index.html cũng không dùng innerHTML và có bảng DAG subtask
        portal_html = (ROOT / "src/opsagent/api/static/index.html").read_text(encoding="utf-8")
        assert "innerHTML" not in portal_html
        assert "dag-table" in portal_html and 'initParams.get("kind")' in portal_html


def test_sop_citations_include_full_metadata(tmp_path: Path) -> None:
    class _GroundedLLM:
        def generate(self, messages, temperature=0.0, **kwargs):
            _ = (messages, temperature, kwargs)
            return type(
                "Resp",
                (),
                {
                    "content": "Mỗi nhân viên chính thức có 14 ngày phép năm [hr-03-quy-che-nghi-phep-2026 §1.1].",
                    "usage": None,
                },
            )()

    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
        kb_dir=ROOT / "data/kb",
        sop_retriever=None,
        sop_llm=_GroundedLLM(),
    )
    with TestClient(app) as client:
        csrf = client.post("/api/login", json={"code": "nhanvien-012"}).json()["csrf_token"]
        res = client.post(
            "/api/sop/ask",
            headers={"X-CSRF-Token": csrf},
            json={"question": "Nhân viên chính thức có bao nhiêu ngày phép năm?"},
        )
        assert res.status_code == 200, res.text
        cites = res.json()["citations"]
        assert cites
        first = cites[0]
        assert first["doc_id"] and first["version"] and first["status"] in {"active", "superseded"}
        assert first["access_level"] in {"public", "internal", "confidential"}
        assert first["title"] and first["excerpt"]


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


def test_workspace_actions_api_uses_session_identity(tmp_path: Path) -> None:
    """`/api/actions` lấy danh tính từ phiên (không phải tham số query) và đòi CSRF khi ghi."""
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
    )
    with TestClient(app) as client:
        assert client.get("/api/actions").status_code == 401
        me = client.post("/api/login", json={"code": "quanly-q1"}).json()
        listed = client.get("/api/actions")
        assert listed.status_code == 200
        assert "ops.create_stock_request" in listed.json()["actions"]
        assert client.post("/api/actions/ops.get_stock", json={"inputs": {}}).status_code == 403
        r = client.post("/api/actions/ops.get_stock", json={"inputs": {}}, headers={"X-CSRF-Token": me["csrf_token"]})
        assert r.status_code == 200
        assert r.json()["status"] == "failed" and r.json()["field"] == "sku"
        assert client.get("/api/workspace").json().keys() >= {"assistant", "mode"}


def test_login_form_checks_password(tmp_path: Path) -> None:
    """Khung đăng nhập thường kiểm mật khẩu demo; thẻ chọn nhanh (không gửi mật khẩu) vẫn chạy."""
    app = create_app(
        tmp_path / "uc03",
        ROOT / "data/hr",
        workflow_factory=_FakeWorkflow,
        schedule_factory=lambda _d: _FakeSchedule(),
        trace_dir=tmp_path / "traces",
    )
    with TestClient(app) as client:
        assert client.post("/api/login", json={"code": "quanly-q1", "password": "sai"}).status_code == 401
        assert client.post("/api/login", json={"code": "khong-co", "password": "gomoc"}).status_code == 401
        assert client.post("/api/login", json={"code": "QuanLy-Q1", "password": "gomoc"}).status_code == 200
        assert client.post("/api/login", json={"code": "quanly-q1"}).status_code == 200
