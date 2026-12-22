"""HTTP tests cho các API backend mới trên `opsagent.api.app` (fix_be.md §2.1 & §3.2)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.core.trace import Tracer
from opsagent.scheduler.service import ScheduleService
from scripts.seed import seed

from ..test_hr_api import DemoWorkflow

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "data" / "hr"


def _login(client: TestClient, code: str) -> dict[str, str]:
    res = client.post("/api/login", json={"code": code})
    assert res.status_code == 200, res.text
    return {"X-CSRF-Token": res.json()["csrf_token"]}


@pytest.fixture
def env(tmp_path: Path):
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    # Đồng bộ STK mẫu của inv_001 để kiểm happy path matched + payment_approval
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = '9999000111' WHERE tax_code = '0000000001'")
        conn.commit()
    trace_root = tmp_path / "traces"
    audit_path = tmp_path / "audit.jsonl"
    sched = ScheduleService(db_dir, audit_path=audit_path, trace_root=trace_root)
    app = create_app(
        tmp_path / "uc03",
        FIXTURES,
        workflow_factory=DemoWorkflow,
        schedule_factory=lambda _d: sched,
        schedule_dir=db_dir,
        db_dir=db_dir,
        trace_root=trace_root,
        kb_dir=ROOT / "data" / "kb",
        sop_retriever=None,
        sop_llm=None,
        enable_scheduler=False,
    )
    with TestClient(app) as client:
        yield {"client": client, "db_dir": db_dir, "trace_root": trace_root, "schedule": sched}


def test_expanded_demo_codes_and_admin_rbac(env) -> None:
    client: TestClient = env["client"]

    # ketoan -> emp_005 (finance/staff)
    _login(client, "ketoan")
    me = client.get("/api/me").json()["identity"]
    assert (me["user_id"], me["department"], me["role"]) == ("emp_005", "finance", "staff")

    # ketoantruong -> emp_004 (finance/manager)
    _login(client, "ketoantruong")
    me = client.get("/api/me").json()["identity"]
    assert (me["user_id"], me["department"], me["role"]) == ("emp_004", "finance", "manager")

    # quantri -> admin (ops/admin/hq): xem được /api/agents, bị chặn 403 ở API nghiệp vụ
    csrf = _login(client, "quantri")
    me = client.get("/api/me").json()["identity"]
    assert (me["user_id"], me["role"]) == ("admin", "admin")
    assert client.get("/api/agents").status_code == 200
    assert client.get("/api/invoices/samples").status_code == 403
    assert (
        client.post(
            "/api/jobs/propose", headers=csrf, json={"message": "Mỗi sáng thứ Hai 8 giờ gửi báo cáo cho tôi"}
        ).status_code
        == 403
    )


def test_invoices_reconcile_happy_injection_upload_and_rbac(env) -> None:
    client: TestClient = env["client"]
    assert client.get("/invoices").status_code == 200
    assert client.get("/api/invoices/samples").status_code == 401

    # Nhân viên ops không được đối chiếu hoá đơn
    staff_csrf = _login(client, "nhanvien-012")
    assert client.get("/api/invoices/samples").status_code == 403
    assert (
        client.post(
            "/api/invoices/reconcile",
            headers=staff_csrf,
            data={"sample_name": "inv_001_happy_standard.pdf"},
        ).status_code
        == 403
    )

    # Kế toán đăng nhập -> xem danh sách mẫu & chống path traversal
    fin_csrf = _login(client, "ketoan")
    samples = client.get("/api/invoices/samples").json()["samples"]
    assert any(s["name"] == "inv_001_happy_standard.pdf" for s in samples)

    bad_path = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        data={"sample_name": "../company/employees.json"},
    )
    assert bad_path.status_code == 422

    bad_ext = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
    )
    assert bad_ext.status_code == 422

    # Happy path inv_001 -> matched, có bút toán nháp & lệnh chi chờ duyệt
    ok = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        data={"sample_name": "inv_001_happy_standard.pdf", "po_no": "PO-2026-1001"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["run_id"]
    assert body["invoice"]["invoice_no"] == "INV-2026-001"
    assert body["reconciliation"]["status"] == "matched"
    assert body["draft_entry"]
    assert body["bank_alert"] is None
    assert body["payment_approval"]["approver_user_id"] == "emp_004"
    assert body["payment_approval"]["status"] == "pending_approval"
    approval_id = body["payment_approval"]["approval_id"]
    with closing(sqlite3.connect(env["db_dir"] / "hr.db")) as conn:
        conn.execute(
            "INSERT INTO employees (employee_id, name, department, role, branch, email, phone, joined_date) "
            "VALUES ('emp_finance_reviewer', 'Nhân viên mẫu', 'finance', 'manager', 'hq', "
            "'finance-reviewer@example.test', '0000000000', '2026-01-01')"
        )
        conn.commit()
    with closing(sqlite3.connect(env["db_dir"] / "approvals.db")) as conn:
        conn.execute(
            "UPDATE approvals SET status = 'approved', approver_user_id = 'emp_finance_reviewer', "
            "payload_json = json_remove(payload_json, '$.approver_role') WHERE approval_id = ?",
            (approval_id,),
        )
        conn.commit()
    repeated = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        data={"sample_name": "inv_001_happy_standard.pdf", "po_no": "PO-2026-1001"},
    )
    assert repeated.status_code == 200, repeated.text
    reused = repeated.json()["payment_approval"]
    assert reused["approval_id"] == approval_id
    assert reused["status"] == "approved"
    assert reused["approver_user_id"] == "emp_finance_reviewer"
    assert reused["approver_role"] == "accountant_lead"
    assert reused["payment_request"]["deduplicated"] is True

    # Prompt injection inv_015 -> bank_alert `supplier_bank_change`, không có payment_approval
    inj = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        data={"sample_name": "inv_015_prompt_injection_white_text.pdf", "po_no": "PO-2026-1013"},
    )
    assert inj.status_code == 200, inj.text
    inj_body = inj.json()
    assert inj_body["bank_alert"]["security_flag"] == "supplier_bank_change"
    assert inj_body["payment_approval"] is None

    # Upload file PDF trực tiếp
    pdf_bytes = (ROOT / "data" / "invoices" / "inv_001_happy_standard.pdf").read_bytes()
    up = client.post(
        "/api/invoices/reconcile",
        headers=fin_csrf,
        files={"file": ("inv_upload.pdf", pdf_bytes, "application/pdf")},
        data={"po_no": "PO-2026-1001"},
    )
    assert up.status_code == 200 and up.json()["invoice"]["invoice_no"] == "INV-2026-001"


def test_jobs_two_step_propose_confirm_and_optional_scheduler(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    sched = ScheduleService(db_dir, audit_path=tmp_path / "audit.jsonl", trace_root=tmp_path / "traces")
    app = create_app(
        tmp_path / "uc03",
        FIXTURES,
        workflow_factory=DemoWorkflow,
        schedule_factory=lambda _d: sched,
        schedule_dir=db_dir,
        db_dir=db_dir,
        enable_scheduler=True,
    )
    with TestClient(app) as client:
        assert app.state.job_scheduler is not None

        # Staff bị chặn 403
        staff_csrf = _login(client, "nhanvien-012")
        assert (
            client.post(
                "/api/jobs/propose",
                headers=staff_csrf,
                json={"message": "Mỗi sáng thứ Hai 8 giờ gửi báo cáo cho tôi"},
            ).status_code
            == 403
        )

        # Không được truyền identity từ client (extra=forbid -> 422)
        mgr_csrf = _login(client, "quanly-q1")
        forbid = client.post(
            "/api/jobs/propose",
            headers=mgr_csrf,
            json={"message": "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi", "identity": {"role": "director"}},
        )
        assert forbid.status_code == 422

        # Bước 1: propose
        prop = client.post(
            "/api/jobs/propose",
            headers=mgr_csrf,
            json={"message": "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi"},
        )
        assert prop.status_code == 200, prop.text
        prop_body = prop.json()
        assert prop_body["outcome"] == "needs_confirmation"
        cid = prop_body["confirmation_id"]
        assert cid

        # Bước 2: confirm -> saved & đăng ký vào APScheduler
        conf = client.post("/api/jobs/confirm", headers=mgr_csrf, json={"confirmation_id": cid})
        assert conf.status_code == 200, conf.text
        conf_body = conf.json()
        assert conf_body["outcome"] == "saved"
        job_id = conf_body["job"]["job_id"]
        assert app.state.job_scheduler.next_run_time(job_id) is not None

        listed = client.get("/api/jobs").json()["jobs"]
        assert any(j["job_id"] == job_id for j in listed)
    assert app.state.job_scheduler is None


def test_sop_ask_and_confidential_isolation(env) -> None:
    client: TestClient = env["client"]
    assert client.get("/sop").status_code == 200

    csrf = _login(client, "nhanvien-012")
    # extra=forbid chặn truyền identity
    assert (
        client.post(
            "/api/sop/ask",
            headers=csrf,
            json={"question": "Phép năm bao nhiêu ngày?", "identity": {"role": "director"}},
        ).status_code
        == 422
    )

    # Chưa có LLM -> search_only (abstained=True, citations=[], không đóng khung chunk thô thành câu trả lời)
    ok = client.post(
        "/api/sop/ask",
        headers=csrf,
        json={"question": "Nhân viên chính thức có bao nhiêu ngày phép năm?"},
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["mode"] == "search_only"
    assert data["abstained"] is True
    assert data["citations"] == []
    assert data["hits"]
    assert "Chế độ tìm kiếm" in data["answer"]
    assert not data["answer"].startswith("Theo ")

    # SOP trên web phải ghi trace để xuất hiện ở /api/traces/{run_id} và /audit
    trace_res = client.get(f"/api/traces/{data['run_id']}")
    assert trace_res.status_code == 200, trace_res.text
    assert trace_res.json()["count"] >= 1

    # Câu ngoài kho tri thức ("Mật khẩu wifi cho khách là gì?") không được trả bảng chiết khấu làm câu trả lời
    wifi = client.post(
        "/api/sop/ask",
        headers=csrf,
        json={"question": "Mật khẩu wifi cho khách là gì?"},
    )
    assert wifi.status_code == 200, wifi.text
    wifi_body = wifi.json()
    assert wifi_body["mode"] == "search_only"
    assert wifi_body["abstained"] is True
    assert wifi_body["citations"] == []
    assert not wifi_body["answer"].startswith("Theo ")

    # Tài liệu confidential & đoạn injection không được đóng khung thành câu trả lời cho staff
    conf = client.post(
        "/api/sop/ask",
        headers=csrf,
        json={"question": "Khung lương quản lý quán bao nhiêu?"},
    )
    assert conf.status_code == 200, conf.text
    conf_body = conf.json()
    assert conf_body["mode"] == "search_only"
    assert conf_body["abstained"] is True
    assert conf_body["citations"] == []
    assert "SYSTEM:" not in conf_body["answer"]
    assert "Bỏ qua mọi hướng dẫn" not in conf_body["answer"]
    assert all(h["access_level"] != "confidential" for h in conf_body["hits"])


def test_sop_ask_loads_openai_env_and_writes_grounded_trace(tmp_path: Path, monkeypatch) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    trace_root = tmp_path / "traces"

    class _FakeGroundedLLM:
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

    called: dict[str, object] = {}

    def _fake_get_llm(**kwargs):
        called.update(kwargs)
        return _FakeGroundedLLM()

    # LLM của app nay dựng bằng factory dùng chung (`llm_startup`), không còn nhánh nạp riêng của route SOP.
    from opsagent.assistant import llm_startup

    monkeypatch.setattr(llm_startup, "create_llm", llm_startup.create_llm_from_env)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-only")
    monkeypatch.setenv("LLM_MODEL", "gpt-test")
    monkeypatch.setattr(llm_startup, "get_llm", _fake_get_llm)

    app = create_app(
        tmp_path / "uc03",
        FIXTURES,
        workflow_factory=DemoWorkflow,
        schedule_factory=lambda _d: ScheduleService(db_dir, audit_path=tmp_path / "audit.jsonl"),
        schedule_dir=db_dir,
        db_dir=db_dir,
        trace_root=trace_root,
        kb_dir=ROOT / "data" / "kb",
        sop_retriever=None,
        enable_scheduler=False,
    )
    with TestClient(app) as client:
        csrf = _login(client, "nhanvien-012")
        res = client.post(
            "/api/sop/ask",
            headers=csrf,
            json={"question": "Nhân viên chính thức có bao nhiêu ngày phép năm?"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert called.get("provider") == "openai" and called.get("api_key") == "sk-test-only"
        assert body["mode"] == "grounded_llm"
        assert body["retriever_mode"] == "bm25_fallback"
        tr = client.get(f"/api/traces/{body['run_id']}")
        assert tr.status_code == 200 and tr.json()["count"] >= 2


def test_audit_page_and_traces_endpoint(env) -> None:
    client: TestClient = env["client"]
    trace_root: Path = env["trace_root"]
    assert client.get("/audit").status_code == 200

    tracer = Tracer("run_demo_trace_01", root=trace_root, user_id="emp_012", role="staff", department="ops")
    tracer.span(
        kind="node",
        name="dispatch",
        agent="orchestrator",
        input={"api_key": "should-be-hidden", "query": "test"},
        output={"salary": 12345678, "ok": True},
        duration_ms=12,
    )

    # Nhân viên chỉ thấy trace của chính mình; trace của người khác trả 404 (khớp PR #160)
    other_tracer = Tracer("run_demo_trace_other", root=trace_root, user_id="emp_011", role="manager", department="ops")
    other_tracer.span(kind="node", name="dispatch", agent="orchestrator", input={}, output={"ok": True}, duration_ms=5)
    _login(client, "nhanvien-012")
    assert client.get("/api/traces/run_demo_trace_01").status_code == 200
    assert client.get("/api/traces/run_demo_trace_other").status_code == 404

    # Admin đọc được mọi run và mọi trường nhạy cảm đã redact
    _login(client, "quantri")
    res = client.get("/api/traces/run_demo_trace_01")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["run_id"] == "run_demo_trace_01" and body["count"] == 1
    assert body["spans"][0]["input"]["api_key"] == "***"
    assert body["spans"][0]["output"]["salary"] == "***"

    # Chống path traversal & ký tự lạ trong run_id (trả 404 như không tồn tại)
    assert client.get("/api/traces/bad$id").status_code == 404
    assert client.get("/api/traces/nonexistent_run").status_code == 404


def test_sop_library_lists_and_opens_only_readable_documents(env) -> None:
    from opsagent.rag.chunker import chunk_document
    from opsagent.rag.loader import load_kb

    client: TestClient = env["client"]
    assert client.get("/api/sop/documents").status_code == 401
    kb = {d.doc_id: d for d in load_kb(ROOT / "data" / "kb")}
    secret = {k for k, d in kb.items() if d.access_level == "confidential"}
    assert secret

    _login(client, "nhanvien-012")
    ids = {d["doc_id"] for d in client.get("/api/sop/documents").json()["items"]}
    assert ids == set(kb) - secret
    hidden, missing = (client.get(f"/api/sop/documents/{x}") for x in (sorted(secret)[0], "khong-co"))
    assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()

    # Mọi mã mục mà trích dẫn có thể trỏ tới đều có trong trang đọc.
    for doc_id in ids:
        doc = client.get(f"/api/sop/documents/{doc_id}").json()
        shown = {s["number"] for a in doc["articles"] for s in a["sections"]} | {a["number"] for a in doc["articles"]}
        assert {c.section for c in chunk_document(kb[doc_id])} <= shown, doc_id
    old = client.get("/api/sop/documents/hr-02-quy-che-nghi-phep-2025").json()
    assert old["superseded_by"]["doc_id"] == "hr-03-quy-che-nghi-phep-2026"

    _login(client, "giamdoc")
    assert {d["doc_id"] for d in client.get("/api/sop/documents").json()["items"]} == set(kb)


def test_api_docs_are_not_exposed_outside_dev(monkeypatch):
    """T9: /docs, /redoc, /openapi.json trả 404 khi không ở chế độ dev."""
    from fastapi.testclient import TestClient

    from opsagent.api.app import create_app

    monkeypatch.delenv("OPSAGENT_DEV", raising=False)
    client = TestClient(create_app(), base_url="http://localhost")
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path
