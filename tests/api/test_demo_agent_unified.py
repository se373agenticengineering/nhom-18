"""Tests hợp nhất `DemoOpsAgent` qua MCP (`inventory_mcp`, `crm_mcp`, `ledger_mcp`), UC-06 và `ask_user`."""

from __future__ import annotations

import json
from pathlib import Path

from opsagent.api.demo_agent import DemoOpsAgent, _default_finance_handler, _default_ops_handler, _default_sales_handler
from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity, Subtask
from opsagent.core.trace import Tracer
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

    pay = fin_handler(
        Subtask(
            id="f4",
            department="finance",
            action="prepare_payment",
            inputs={"supplier_id": "0000000001", "amount": 5_000_000, "ref": "PO-2026-1001"},
        ),
        fin_staff,
    )
    assert pay.status == "waiting_approval" and pay.approval_id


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

        # 2. Lượt sau dùng cùng thread_id -> ghép ngữ cảnh cũ vào prompt gửi cho LLM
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

        # 3. Tạo lịch báo cáo định kỳ qua chat (UC-06)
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
