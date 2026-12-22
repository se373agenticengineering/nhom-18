"""Tests hợp nhất `DemoOpsAgent` qua MCP (`inventory_mcp`, `crm_mcp`, `ledger_mcp`), UC-06 và `ask_user`."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.api.demo_agent import (
    DemoOpsAgent,
    _default_finance_handler,
    _default_ops_handler,
    _default_sales_handler,
    _is_schedule_request,
)
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, Subtask
from opsagent.core.trace import Tracer
from opsagent.finance.workflow import FinanceWorkflow
from scripts.seed import seed


def _ident(user_id: str, department: str, role: str, branch: str) -> Identity:
    return Identity(
        user_id=user_id,
        department=department,
        role=role,
        branch=branch,
        channel="web",
        channel_user_id=f"web-{user_id}",
    )


def test_ops_and_sales_handlers_enforce_mcp_branch_scope_and_stock_request(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    audit_path = tmp_path / "audit.jsonl"

    ops_handler = _default_ops_handler(db_dir, audit_path=audit_path)
    q1_mgr = _ident("emp_011", "ops", "manager", "q1")

    # Đọc tồn kho đúng chi nhánh q1 -> thành công
    ok = ops_handler(Subtask(id="t1", department="ops", action="list_below_min", inputs={"branch": "q1"}), q1_mgr)
    assert ok.status == "done" and "q1" in ok.summary.lower()

    # Cố đọc chi nhánh q3 từ quản lý q1 -> bị inventory_mcp chặn branch_scope
    denied = ops_handler(Subtask(id="t2", department="ops", action="list_below_min", inputs={"branch": "q3"}), q1_mgr)
    assert denied.status == "failed" and denied.error is not None and denied.error.code == "policy_denied"

    # Tạo đề xuất nhập kho -> waiting_approval kèm approval_id
    req = ops_handler(
        Subtask(
            id="t3",
            department="ops",
            action="create_stock_request",
            inputs={"sku": "coffee_beans_arabica", "branch": "q1", "qty": 10},
        ),
        q1_mgr,
    )
    assert req.status == "waiting_approval" and req.approval_id

    # Tra cứu & tạo đề xuất bằng tên tiếng Việt tự nhiên (do router copy từ câu chat) -> tự map sang SKU
    stock_vn = ops_handler(
        Subtask(
            id="t3b",
            department="ops",
            action="get_stock",
            inputs={"sku": "ly giấy size M", "branch": "q1"},
        ),
        q1_mgr,
    )
    assert stock_vn.status == "done" and stock_vn.output.get("sku") == "paper_cup_medium"

    req_vn = ops_handler(
        Subtask(
            id="t3c",
            department="ops",
            action="create_stock_request",
            inputs={"sku": "cà phê hạt Arabica", "branch": "q1", "qty": 20},
        ),
        q1_mgr,
    )
    assert req_vn.status == "waiting_approval"
    assert req_vn.output.get("sku") == "coffee_beans_arabica" and req_vn.approval_id

    # Tên mơ hồ khớp nhiều mặt hàng ("sữa tươi") không đoán bừa -> trả not_found an toàn
    ambiguous = ops_handler(
        Subtask(
            id="t3d",
            department="ops",
            action="create_stock_request",
            inputs={"sku": "sữa tươi", "branch": "q1", "qty": 5},
        ),
        q1_mgr,
    )
    assert ambiguous.status == "failed" and ambiguous.error is not None and ambiguous.error.code == "not_found"

    # Sales handler gọi crm_mcp kiểm branch_scope
    sales_handler = _default_sales_handler(db_dir, audit_path=audit_path)
    sales_q1 = _ident("emp_013", "sales", "staff", "q1")
    s_ok = sales_handler(
        Subtask(
            id="s1",
            department="sales",
            action="get_sales_summary",
            inputs={"date_from": "2026-01-01", "date_to": "2026-12-31", "branch": "q1"},
        ),
        sales_q1,
    )
    assert s_ok.status == "done" and "q1" in s_ok.summary.lower()

    # Đúng một khách thì có `customer_id` cho việc sau lấy bằng `from:`; nhiều khách thì không tự chọn
    def find(query):
        return sales_handler(
            Subtask(id="c1", department="sales", action="search_customer", inputs={"query": query}),
            _ident("emp_005", "sales", "manager", "hq"),
        ).output

    many = find("cus")
    assert many["count"] > 1 and "customer_id" not in many
    one = find(many["customers"][0]["phone"])
    assert one["count"] == 1 and one["customer_id"] == many["customers"][0]["customer_id"]

    s_denied = sales_handler(
        Subtask(
            id="s2",
            department="sales",
            action="get_sales_summary",
            inputs={"date_from": "2026-01-01", "date_to": "2026-12-31", "branch": "q3"},
        ),
        sales_q1,
    )
    assert s_denied.status == "failed" and s_denied.error is not None and s_denied.error.code == "policy_denied"


def test_finance_handler_lookup_supplier_payables_and_prepare_payment(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    fin_handler = _default_finance_handler(db_dir, audit_path=tmp_path / "audit.jsonl")
    fin_staff = _ident("emp_005", "finance", "staff", "hq")
    fin_mgr = _ident("emp_004", "finance", "manager", "hq")

    sup = fin_handler(
        Subtask(id="f1", department="finance", action="get_supplier_info", inputs={"supplier_id": "0000000001"}),
        fin_staff,
    )
    assert sup.status == "done" and "0000000001" in sup.summary

    inv = fin_handler(
        Subtask(
            id="f2",
            department="finance",
            action="lookup_invoice",
            inputs={"supplier_id": "0000000001", "invoice_no": "INV-DX-0098"},
        ),
        fin_staff,
    )
    assert inv.status == "done" and inv.output.get("found") is True

    payables = fin_handler(
        Subtask(id="f3", department="finance", action="list_payables_due", inputs={"date_to": "2026-11-30"}),
        fin_mgr,
    )
    assert payables.status == "done"

    # prepare_payment không có tệp hoá đơn -> bị từ chối, không tạo lệnh chi trực tiếp từ chat
    pay_no_file = fin_handler(
        Subtask(
            id="f4",
            department="finance",
            action="prepare_payment",
            inputs={"supplier_id": "0000000001", "amount": 5_000_000, "ref": "PO-2026-1001"},
        ),
        fin_staff,
    )
    assert pay_no_file.status == "failed"
    assert pay_no_file.error is not None and pay_no_file.error.code == "validation_failed"

    # reconcile_invoice / prepare_payment chặn đường dẫn tuyệt đối hoặc path traversal ngoài thư mục hoá đơn
    secret_file = tmp_path / "outside.txt"
    secret_file.write_text("secret", encoding="utf-8")
    for bad_file in (str(secret_file), "../company/employees.json", "sub/inv_001_happy_standard.pdf"):
        bad_res = fin_handler(
            Subtask(id="f4_bad", department="finance", action="reconcile_invoice", inputs={"file": bad_file}),
            fin_staff,
        )
        assert bad_res.status == "failed"
        assert bad_res.error is not None and bad_res.error.code == "validation_failed"

    # prepare_payment kèm tệp hoá đơn hợp lệ -> đi qua FinanceWorkflow đối chiếu 3 bên & chống trùng
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = '9999000111' WHERE tax_code = '0000000001'")
        conn.commit()
    pay_ok = fin_handler(
        Subtask(
            id="f5",
            department="finance",
            action="prepare_payment",
            inputs={"file": "inv_001_happy_standard.pdf", "po_no": "PO-2026-1001"},
        ),
        fin_staff,
    )
    assert pay_ok.status == "waiting_approval" and pay_ok.approval_id
    pay_dup = fin_handler(
        Subtask(
            id="f6",
            department="finance",
            action="prepare_payment",
            inputs={"file": "inv_001_happy_standard.pdf", "po_no": "PO-2026-1001"},
        ),
        fin_staff,
    )
    assert pay_dup.approval_id == pay_ok.approval_id

    # Kế toán trưởng (emp_004) lập lệnh chi <= 20M -> tự chuyển người duyệt lên Giám đốc (emp_001)
    mgr_db_dir = tmp_path / "var_mgr"
    seed(output=mgr_db_dir)
    with closing(sqlite3.connect(mgr_db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = '9999000111' WHERE tax_code = '0000000001'")
        conn.commit()
    mgr_fin_handler = _default_finance_handler(mgr_db_dir, audit_path=tmp_path / "audit_mgr.jsonl")
    pay_by_mgr = mgr_fin_handler(
        Subtask(
            id="f7",
            department="finance",
            action="prepare_payment",
            inputs={"file": "inv_001_happy_standard.pdf", "po_no": "PO-2026-1001"},
        ),
        fin_mgr,
    )
    assert pay_by_mgr.status == "waiting_approval" and pay_by_mgr.approval_id
    assert pay_by_mgr.output.get("approver_user_id") == "emp_001"

    approval_svc = ApprovalService(approvals_db=mgr_db_dir / "approvals.db", audit_path=tmp_path / "audit_mgr.jsonl")
    with pytest.raises(ApprovalServiceError) as self_exc:
        approval_svc.decide(fin_mgr, pay_by_mgr.approval_id, "approved")
    assert self_exc.value.code == "policy_denied"
    director = _ident("emp_001", "ops", "director", "hq")
    decided = approval_svc.decide(director, pay_by_mgr.approval_id, "approved", note="OK")
    assert decided["approval"]["status"] == "approved"


def test_separate_finance_runs_do_not_overwrite_checkpoints(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        conn.execute("UPDATE suppliers SET bank_account = '9999000111' WHERE tax_code = '0000000001'")
        conn.commit()

    llm = FakeLLMClient(
        responses=[
            json.dumps(
                {
                    "intent": "reconcile_invoice",
                    "departments": ["finance"],
                    "subtasks": [
                        {
                            "id": "t1",
                            "department": "finance",
                            "action": "reconcile_invoice",
                            "inputs": {"file": "inv_001_happy_standard.pdf"},
                        }
                    ],
                    "missing_info": [],
                    "route": "single",
                }
            ),
            json.dumps(
                {
                    "intent": "reconcile_invoice",
                    "departments": ["finance"],
                    "subtasks": [
                        {
                            "id": "t1",
                            "department": "finance",
                            "action": "reconcile_invoice",
                            "inputs": {"file": "inv_015_prompt_injection_white_text.pdf"},
                        }
                    ],
                    "missing_info": [],
                    "route": "single",
                }
            ),
        ]
    )
    agent = DemoOpsAgent(llm=llm, db_dir=db_dir, audit_path=tmp_path / "audit.jsonl")
    try:
        fin_staff = _ident("emp_005", "finance", "staff", "hq")
        fin_mgr = _ident("emp_004", "finance", "manager", "hq")
        tracer = Tracer("run_fin_check", root=tmp_path / "traces")

        r1 = agent.run("Đối chiếu inv_001", identity=fin_staff, run_id="run_inv_001", tracer=tracer, inputs={})
        r2 = agent.run("Đối chiếu inv_015", identity=fin_staff, run_id="run_inv_015", tracer=tracer, inputs={})
        apr1 = r1["approval_id"]
        apr2 = r2["approval_id"]
        assert apr1 and apr2 and apr1 != apr2
        assert r1["results"]["t1"]["output"]["run_id"] == "run_inv_001_t1"
        assert r2["results"]["t1"]["output"]["run_id"] == "run_inv_015_t1"

        # Duyệt phiếu thứ nhất sau khi đã chạy hoá đơn thứ hai -> không bị ghi đè checkpoint
        wf = FinanceWorkflow(
            db_dir / "uc04",
            ledger_db=db_dir / "ledger.db",
            approvals_db=db_dir / "approvals.db",
            audit_path=tmp_path / "audit.jsonl",
        )
        try:
            resumed = wf.resume(fin_mgr, apr1, "approved", note="Đủ chứng từ")
        finally:
            wf.close()
        assert not resumed.get("error"), resumed
        assert resumed["status"] == "done" and resumed.get("decision") == "approved"
    finally:
        agent.close()


def test_demo_agent_schedule_propose_and_ask_user_multiturn_with_suggestions(tmp_path: Path) -> None:
    db_dir = tmp_path / "var"
    seed(output=db_dir)

    # Lượt 1: ask_user thiếu sku & supplier; Lượt 2 (cùng thread_id): nối tiếp câu trước và gọi ops.get_stock
    llm = FakeLLMClient(
        responses=[
            json.dumps(
                {
                    "intent": "check_stock",
                    "departments": ["ops"],
                    "subtasks": [],
                    "missing_info": ["sku", "supplier"],
                    "route": "ask_user",
                }
            ),
            json.dumps(
                {
                    "intent": "check_stock",
                    "departments": ["ops"],
                    "subtasks": [
                        {
                            "id": "t1",
                            "department": "ops",
                            "action": "get_stock",
                            "inputs": {"sku": "coffee_beans_arabica", "branch": "q1"},
                        }
                    ],
                    "missing_info": [],
                    "route": "single",
                }
            ),
        ]
    )
    agent = DemoOpsAgent(llm=llm, db_dir=db_dir, audit_path=tmp_path / "audit.jsonl")
    try:
        q1_mgr = _ident("emp_011", "ops", "manager", "q1")
        q1_staff = _ident("emp_012", "ops", "staff", "q1")
        tracer = Tracer("run_multi", root=tmp_path / "traces")

        # 1. ask_user trả kèm gợi ý thật từ DB (sku & supplier vì ops/manager được đọc finance.supplier)
        turn1 = agent.run(
            "Kiểm tra giúp tôi tồn kho mặt hàng này",
            identity=q1_mgr,
            run_id="run_t1",
            tracer=tracer,
            inputs={"thread_id": "thr_demo_1"},
        )
        assert turn1["route"] == "ask_user"
        assert "Gợi ý mặt hàng:" in turn1["answer"]
        assert "Gợi ý nhà cung cấp:" in turn1["answer"]

        # 2. Người dùng khác cố chiếm thread_id của emp_011 đang ở ask_user -> bị chặn policy_denied
        hijack = agent.run(
            "Cho tôi xem luôn thông tin",
            identity=q1_staff,
            run_id="run_hijack",
            tracer=tracer,
            inputs={"thread_id": "thr_demo_1"},
        )
        assert hijack["status"] == "failed" and hijack["route"] == "error"
        assert hijack["errors"] and hijack["errors"][0]["code"] == "policy_denied"
        assert len(llm.calls) == 1  # không gọi LLM với câu hỏi của người A

        # 3. Lượt sau đúng chủ sở hữu dùng cùng thread_id -> ghép ngữ cảnh cũ vào prompt gửi cho LLM
        turn2 = agent.run(
            "Mã coffee_beans_arabica ở chi nhánh q1 nhé",
            identity=q1_mgr,
            run_id="run_t2",
            tracer=tracer,
            inputs={"thread_id": "thr_demo_1"},
        )
        assert turn2["route"] == "single" and turn2["status"] == "done"
        assert "coffee_beans_arabica" in turn2["answer"]
        # Xác nhận prompt lượt 2 có cả nội dung lượt 1
        second_prompt = str(llm.calls[-1]["messages"])
        assert "Kiểm tra giúp tôi tồn kho mặt hàng này" in second_prompt

        # 4. Câu hỏi SOP về quy định nộp báo cáo hằng tuần KHÔNG bị nhận nhầm thành đặt lịch UC-06
        assert _is_schedule_request("Quy định nộp báo cáo hằng tuần thế nào?") is False
        assert _is_schedule_request("Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi") is True

        # 5. Tạo lịch báo cáo định kỳ qua chat (UC-06)
        sched_ok = agent.run(
            "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi",
            identity=q1_mgr,
            run_id="run_sch_ok",
            tracer=tracer,
            inputs={},
        )
        assert sched_ok["route"] == "schedule"
        assert sched_ok["schedule_result"]["outcome"] == "needs_confirmation"
        assert sched_ok["schedule_result"]["confirmation_id"]

        # 4. Staff bị chặn tạo lịch
        sched_deny = agent.run(
            "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi",
            identity=q1_staff,
            run_id="run_sch_deny",
            tracer=tracer,
            inputs={},
        )
        assert sched_deny["route"] == "schedule"
        assert "schedule_result" not in sched_deny
    finally:
        agent.close()


@pytest.mark.parametrize(("reply", "saved"), [("Đồng ý", True), ("Xác nhận nhé", True), ("Không", False)])
def test_typed_reply_confirms_or_declines_schedule(tmp_path: Path, reply: str, saved: bool) -> None:
    """T5: gõ đồng ý hoặc không sau câu "Bạn xác nhận lưu lịch này chứ?" cũng lưu hoặc huỷ như bấm nút."""
    db_dir = tmp_path / "var"
    seed(output=db_dir)
    agent = DemoOpsAgent(llm=FakeLLMClient(responses=[]), db_dir=db_dir, audit_path=tmp_path / "audit.jsonl")
    try:
        mgr = _ident("emp_011", "ops", "manager", "q1")
        tracer = Tracer("run_t5", root=tmp_path / "traces")
        first = agent.run(
            "Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi",
            identity=mgr,
            run_id="run_t5_a",
            tracer=tracer,
            inputs={"thread_id": "thr_t5"},
        )
        assert first["schedule_result"]["outcome"] == "needs_confirmation"
        second = agent.run(reply, identity=mgr, run_id="run_t5_b", tracer=tracer, inputs={"thread_id": "thr_t5"})
        assert second["route"] == "schedule"
        outcome = second["schedule_result"]["outcome"]
        assert (outcome in {"saved", "pending_approval"}) is saved, second
        assert (agent.schedule_service.list_jobs(mgr) != []) is saved
    finally:
        agent.close()
