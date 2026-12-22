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
        # Gỗ Mộc Workspace: mọi trang dùng chung khung web/app.js; "/" chuyển sang Tổng quan.
        pages = (
            "/",
            "/home",
            "/login",
            "/inventory",
            "/sales",
            "/approvals",
            "/assistant",
            "/hr",
            "/invoices",
            "/sop",
            "/jobs",
            "/agents",
            "/evals",
            "/audit",
        )
        for route in pages:
            resp = client.get(route)
            assert resp.status_code == 200, route
            assert "innerHTML" not in resp.text, route
            assert "/web/app.js" in resp.text and "/web/shared.js" not in resp.text, route
        assert client.get("/web/app.css").status_code == 200
        app_js = client.get("/web/app.js")
        assert app_js.status_code == 200
        assert "innerHTML" not in app_js.text
        assert "ws-collapse" in app_js.text and "ws.sidebar" in app_js.text
        assert "Asia/Ho_Chi_Minh" in app_js.text and "vnToday" in app_js.text  # ngày nghiệp vụ theo giờ Việt Nam
        for page in ("/sales", "/"):
            html = client.get(page).text
            assert "toISOString().slice(0, 10)" not in html, page  # cắt theo UTC làm lệch ngày quanh nửa đêm
            assert "ws.vnToday()" in html, page
        assert "resetChat" in app_js.text and "/api/assistant/threads" in app_js.text
        login_html = client.get("/login").text
        # Thẻ chọn nhanh Marketing được ẩn có chủ đích (#250); tài khoản vẫn đăng nhập được bằng cách gõ.
        for code in set(DEMO_CODES) - {"marketing", "marketingtruong"}:
            assert f'"{code}"' in login_html, f"trang đăng nhập thiếu mã demo {code}"

        # Thành phần chính của từng trang
        assert "Bút toán nháp" in client.get("/invoices").text
        assert "/api/jobs/propose" in client.get("/jobs").text
        audit_html = client.get("/audit").text
        assert "/api/audit?" in audit_html and "/api/traces/" in audit_html
        assert "a-via" in audit_html
        sales_html = client.get("/sales").text
        assert "sales.get_sales_summary" in sales_html and "sales.search_customer" in sales_html
        approvals_html = client.get("/approvals").text
        assert "/api/assistant/approvals/" in approvals_html and "Chờ tôi duyệt" in approvals_html
        sop_html = client.get("/sop").text
        assert "/api/sop/documents" in sop_html and "superseded" in sop_html and "cite-ref" in app_js.text
        hr_html = client.get("/hr").text
        assert "/api/attendance" in hr_html
        assert "/api/leave" in hr_html and "leave-msg" in hr_html and "ws-chips" in hr_html and "clarifyForm" in hr_html
        assert "Phép còn lại" in hr_html and "Mã đơn" in hr_html and "Ghi chú duyệt" in hr_html
        assert "personLabel" in hr_html and "personLabel" in client.get("/home").text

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
        assert first["section_title"] == "1.1 Nhân viên chính thức"
        doc = client.get(f"/api/sop/documents/{first['doc_id']}").json()
        [section] = [s for a in doc["articles"] for s in a["sections"] if s["number"] == first["section"]]
        assert section["text"].startswith(first["excerpt"][:60])  # bấm trích dẫn phải tới đúng đoạn đã trích


def test_demo_codes_and_invoice_rbac(tmp_path: Path, monkeypatch) -> None:
    assert {"ketoan", "ketoantruong", "quantri"} <= set(DEMO_CODES)
    # .env của máy dev có thể đặt COMPANY_DATA_DIR tương đối; chdir xong sẽ không còn tìm thấy dữ liệu gốc.
    monkeypatch.setenv("COMPANY_DATA_DIR", str(ROOT / "data/company"))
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
        threads_res = client.get("/api/assistant/threads")
        assert threads_res.status_code == 200 and threads_res.json() == {"threads": []}
        assert client.delete("/api/assistant/threads/thr_missing").status_code == 403
        assert (
            client.delete("/api/assistant/threads/thr_missing", headers={"X-CSRF-Token": me["csrf_token"]}).status_code
            == 404
        )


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
