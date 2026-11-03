"""Unit tests for core schemas and validators."""

import operator

import pytest
from pydantic import ValidationError

from opsagent.core.schemas import (
    AccessLevel,
    ApprovalRequest,
    ErrorInfo,
    Identity,
    OpsRequest,
    ScheduledJob,
    Subtask,
    SubtaskResult,
    merge_dict,
)


def test_valid_identity():
    ident = Identity(
        user_id="emp_017",
        department="ops",
        role="staff",
        branch="q3",
        channel="telegram",
        channel_user_id="tg_12345",
    )
    assert ident.user_id == "emp_017"
    assert ident.department == "ops"


def test_valid_single_ops_request():
    req = OpsRequest(
        intent="Xem tồn kho sữa tươi ở quán Q3",
        departments=["ops"],
        subtasks=[
            Subtask(
                id="t1",
                department="ops",
                action="get_stock",
                inputs={"sku": "milk_fresh", "branch": "q3"},
            )
        ],
        route="single",
    )
    assert req.route == "single"
    assert len(req.subtasks) == 1


def test_single_route_requires_exactly_one_subtask():
    # 0 subtasks -> fail
    with pytest.raises(ValidationError, match="route == 'single' requires exactly 1 subtask"):
        OpsRequest(
            intent="Xem tồn kho",
            departments=["ops"],
            subtasks=[],
            route="single",
        )

    # 2 subtasks -> fail
    with pytest.raises(ValidationError, match="route == 'single' requires exactly 1 subtask"):
        OpsRequest(
            intent="Xem tồn kho và doanh thu",
            departments=["ops", "sales"],
            subtasks=[
                Subtask(id="t1", department="ops", action="get_stock"),
                Subtask(id="t2", department="sales", action="get_sales"),
            ],
            route="single",
        )


def test_sop_route_validation():
    # Valid SOP request with empty subtasks
    req = OpsRequest(
        intent="Quy trình mở ca quán gồm những bước nào?",
        departments=[],
        subtasks=[],
        route="sop",
    )
    assert req.route == "sop"
    assert req.subtasks == []

    # Invalid SOP request with subtasks -> fail
    with pytest.raises(ValidationError, match="route == 'sop' requires empty subtasks"):
        OpsRequest(
            intent="Quy trình mở ca quán",
            departments=["ops"],
            subtasks=[Subtask(id="t1", department="ops", action="get_sop")],
            route="sop",
        )


def test_ask_user_missing_info_constraint():
    # route == "ask_user" but missing_info is empty -> fail
    with pytest.raises(ValidationError, match="route == 'ask_user' requires non-empty missing_info"):
        OpsRequest(
            intent="Đặt sữa giúp em",
            departments=["ops"],
            route="ask_user",
            missing_info=[],
        )

    # route != "ask_user" but missing_info has items -> fail
    with pytest.raises(ValidationError, match="missing_info must be empty unless route == 'ask_user'"):
        OpsRequest(
            intent="Đặt sữa giúp em",
            departments=["ops"],
            subtasks=[Subtask(id="t1", department="ops", action="create_request")],
            route="single",
            missing_info=["loại sữa", "số lượng"],
        )

    # Valid ask_user
    req = OpsRequest(
        intent="Đặt sữa giúp em",
        departments=["ops"],
        route="ask_user",
        missing_info=["loại sữa Vinamilk hay TH", "số lượng hộp"],
    )
    assert req.route == "ask_user"
    assert len(req.missing_info) == 2


def test_valid_dag_multi_subtasks():
    # t1 (ops) -> t2 (finance depends on t1)
    req = OpsRequest(
        intent="Đặt thêm 50 hộp sữa và báo kế toán chuẩn bị thanh toán",
        departments=["ops", "finance"],
        subtasks=[
            Subtask(id="t1", department="ops", action="create_stock_request"),
            Subtask(
                id="t2",
                department="finance",
                action="prepare_payment",
                depends_on=["t1"],
            ),
        ],
        route="multi",
    )
    assert len(req.subtasks) == 2
    assert req.subtasks[1].depends_on == ["t1"]


def test_subtask_cycle_detection():
    # Direct cycle: t1 -> t2 and t2 -> t1
    with pytest.raises(ValidationError, match="Cyclic dependency detected"):
        OpsRequest(
            intent="Việc lặp",
            departments=["ops", "finance"],
            subtasks=[
                Subtask(id="t1", department="ops", action="a1", depends_on=["t2"]),
                Subtask(id="t2", department="finance", action="a2", depends_on=["t1"]),
            ],
            route="multi",
        )

    # Self-dependency: t1 -> t1
    with pytest.raises(ValidationError, match="cannot depend on itself"):
        OpsRequest(
            intent="Tự phụ thuộc",
            departments=["ops"],
            subtasks=[
                Subtask(id="t1", department="ops", action="a1", depends_on=["t1"]),
            ],
            route="multi",
        )


def test_subtask_non_existent_dependency():
    with pytest.raises(ValidationError, match="depends on non-existent subtask 't99'"):
        OpsRequest(
            intent="Phụ thuộc không tồn tại",
            departments=["ops"],
            subtasks=[
                Subtask(id="t1", department="ops", action="a1", depends_on=["t99"]),
            ],
            route="multi",
        )


def test_subtask_result_and_error_info():
    res = SubtaskResult(
        subtask_id="t1",
        department="finance",
        status="done",
        summary="Đã đối chiếu thành công hoá đơn INV-001",
        output={"matched": True, "amount": 1500000},
        approval_id="apr_01JABCXYZ",
    )
    assert res.status == "done"
    assert res.approval_id == "apr_01JABCXYZ"

    err = ErrorInfo(
        code="tool_timeout",
        message="Kết nối tới cơ sở dữ liệu kho bị quá thời gian",
        retryable=True,
    )
    assert err.retryable is True


def test_approval_request():
    apr = ApprovalRequest(
        approval_id="apr_01JABC123",
        run_id="run_01JABC999",
        kind="payment_request",
        title="Lệnh chi 50 hộp sữa Vinamilk",
        payload={"supplier": "Vinamilk", "amount": 1200000},
        requested_by="emp_017",
        approver_user_id="emp_001",
    )
    assert apr.status == "pending_approval"
    assert apr.kind == "payment_request"


def test_scheduled_job_rejects_created_by_job():
    ident = Identity(
        user_id="emp_005",
        department="ops",
        role="manager",
        branch="binh_thanh",
        channel="web",
        channel_user_id="web_session_1",
    )

    with pytest.raises(ValidationError, match="created_by_job must be False"):
        ScheduledJob(
            job_id="job_01",
            owner=ident,
            cron="0 8 * * 1",
            metrics=["revenue_by_branch"],
            channel="telegram",
            created_by_job=True,
        )


def test_ops_state_parallel_reducer():
    # Mô phỏng 2 nhánh subtask cập nhật đồng thời
    branch_1_results = {
        "t1": SubtaskResult(
            subtask_id="t1",
            department="ops",
            status="done",
            summary="Kiểm kho xong",
        )
    }
    branch_2_results = {
        "t2": SubtaskResult(
            subtask_id="t2",
            department="finance",
            status="done",
            summary="Kiểm ngân sách xong",
        )
    }

    # Reducer merge_dict
    merged_results = merge_dict(branch_1_results, branch_2_results)
    assert len(merged_results) == 2
    assert "t1" in merged_results and "t2" in merged_results

    # Reducer operator.add cho errors
    err1 = [ErrorInfo(code="tool_timeout", message="Timeout kho")]
    err2 = [ErrorInfo(code="internal", message="Lỗi db")]
    merged_errors = operator.add(err1, err2)
    assert len(merged_errors) == 2


def test_shared_models_and_usage_add():
    from opsagent.core.schemas import (
        AssistantTurn,
        LLMResponse,
        Message,
        ToolCall,
        ToolResult,
        Usage,
    )

    tc = ToolCall(id="call_1", name="get_invoice", args={"id": "INV01"})
    assert tc.name == "get_invoice"

    msg = Message(role="assistant", tool_calls=[tc])
    assert len(msg.tool_calls) == 1

    turn = AssistantTurn(content="Hello", tool_calls=[tc])
    assert turn.content == "Hello"
    assert isinstance(turn.usage, Usage)

    tr = ToolResult(tool_name="get_invoice", status="ok", data={"amount": 100})
    assert tr.is_success() is True

    # Kiểm tra cộng dồn tại chỗ (in-place mutation) của Usage.add()
    u1 = Usage(tokens_in=100, tokens_out=50, cached_tokens=20, cost_usd=0.01)
    u2 = Usage(tokens_in=50, tokens_out=25, cached_tokens=10, cost_usd=0.005)
    u_ret = u1.add(u2)

    # In-place: u1 tự tăng giá trị và u_ret chính là u1
    assert u_ret is u1
    assert u1.tokens_in == 150
    assert u1.tokens_out == 75
    assert u1.cached_tokens == 30
    assert u1.cost_usd == 0.015

    # Thử gọi add bỏ qua return (như trong loop #100: state.usage.add(turn.usage))
    u_loop = Usage()
    u_loop.add(Usage(tokens_in=5, tokens_out=2))
    assert u_loop.tokens_in == 5
    assert u_loop.tokens_out == 2

    resp = LLMResponse(content="Done", tool_calls=[tc], usage=u1, model="gemini-2.5-flash", provider="gemini")
    assert resp.provider == "gemini"


def test_access_level():
    # §0 AccessLevel
    public_level: AccessLevel = "public"
    assert public_level in ("public", "internal", "confidential")
