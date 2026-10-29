"""Unit tests cho Tool Registry (opsagent.core.tools) theo Issue #17.

Bao quát 4 tiêu chí nghiệm thu (Acceptance Criteria):
1. Chạy tool quá timeout -> trả status 'error', code 'tool_timeout', không crash.
2. Tool lỗi retryable -> thử lại tối đa 2 lần trước khi báo lỗi.
3. Agent gọi tool ngoài allowlist -> trả status 'denied', không gọi hàm thật.
4. LLM truyền tham số thiếu/sai kiểu -> trả status 'invalid_param', kèm hint sửa.

Và các kịch bản bảo mật, crash-proof, no_data, RBAC policy hook.
"""

import time
import pytest
from opsagent.core.schemas import Identity
from opsagent.core.tools import (
    RetryableToolError,
    Tool,
    ToolRegistry,
    ToolResult,
)


@pytest.fixture
def sample_identity() -> Identity:
    """Fixture cung cấp Identity mẫu hợp lệ theo contracts.md."""
    return Identity(
        user_id="NV001",
        role="staff",
        department="finance",
        branch="q1",
        channel="web",
        channel_user_id="user_123",
    )


@pytest.fixture
def registry() -> ToolRegistry:
    """Fixture cung cấp một ToolRegistry sạch để test."""
    return ToolRegistry()


# =============================================================================
# 1. AC 1: Timeout handling
# =============================================================================
def test_tool_timeout_handling(sample_identity: Identity, registry: ToolRegistry):
    """AC 1: Tool chạy quá timeout (ví dụ timeout=0.1s nhưng sleep 0.5s)
    -> Trả status='error', code='tool_timeout', không crash agent.
    """
    called_count = 0

    @registry.register(name="slow_tool", timeout=0.1, max_retries=0)
    def slow_tool(identity: Identity, delay: float) -> str:
        nonlocal called_count
        called_count += 1
        time.sleep(delay)
        return "done"

    result = registry.execute(
        "slow_tool",
        identity=sample_identity,
        inputs={"delay": 0.3},
        allowlist=["slow_tool"],
    )

    assert result.status == "error"
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "tool_timeout"
    assert result.error.retryable is True
    assert "timeout" in result.error.message.lower()
    assert result.retry_count == 0


# =============================================================================
# 2. AC 2: Retry handling
# =============================================================================
def test_tool_retry_fails_eventually(sample_identity: Identity, registry: ToolRegistry):
    """AC 2: Tool gặp RetryableToolError liên tục -> thử lại đúng max_retries (2 lần, tổng 3 lần gọi)."""
    calls = 0

    @registry.register(name="flaky_tool", max_retries=2)
    def flaky_tool(identity: Identity, target: str) -> str:
        nonlocal calls
        calls += 1
        raise RetryableToolError("Mạng chập chờn, vui lòng thử lại")

    result = registry.execute(
        "flaky_tool",
        identity=sample_identity,
        inputs={"target": "api"},
        allowlist=["flaky_tool"],
    )

    assert result.status == "error"
    assert calls == 3  # Lần 0 (đầu tiên) + 2 lần retry
    assert result.retry_count == 2
    assert "Mạng chập chờn" in result.error.message


def test_tool_retry_recovers_successfully(sample_identity: Identity, registry: ToolRegistry):
    """Tool gặp RetryableToolError ở lần đầu, nhưng thành công ở lần retry thứ 2."""
    calls = 0

    @registry.register(name="recovering_tool", max_retries=2)
    def recovering_tool(identity: Identity, target: str) -> dict:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise RetryableToolError("Lỗi tạm thời")
        return {"status": "success", "attempt": calls}

    result = registry.execute(
        "recovering_tool",
        identity=sample_identity,
        inputs={"target": "api"},
        allowlist=["recovering_tool"],
    )

    assert result.status == "ok"
    assert calls == 2
    assert result.retry_count == 1
    assert result.data == {"status": "success", "attempt": 2}


# =============================================================================
# 3. AC 3: Agent allowlist enforcement
# =============================================================================
def test_tool_allowlist_denial(sample_identity: Identity, registry: ToolRegistry):
    """AC 3: Agent gọi tool ngoài allowlist -> trả status='denied', không gọi hàm thật."""
    was_called = False

    @registry.register(name="sensitive_tool")
    def sensitive_tool(identity: Identity) -> str:
        nonlocal was_called
        was_called = True
        return "secret"

    result = registry.execute(
        "sensitive_tool",
        identity=sample_identity,
        inputs={},
        agent_dept="finance",
        allowlist=["read_invoice", "check_balance"],  # Không có sensitive_tool
    )

    assert result.status == "denied"
    assert not was_called  # Hàm thật tuyệt đối không được gọi
    assert result.error is not None
    assert result.error.code == "policy_denied"
    assert "allowlist" in result.error.message.lower()


# =============================================================================
# 4. AC 4: Parameter validation & hints
# =============================================================================
def test_tool_invalid_params_missing_field(sample_identity: Identity, registry: ToolRegistry):
    """AC 4: LLM thiếu tham số bắt buộc -> trả status='invalid_param', kèm hint hướng dẫn."""
    @registry.register(name="create_order")
    def create_order(identity: Identity, item_id: str, quantity: int) -> dict:
        return {"item_id": item_id, "quantity": quantity}

    # Thiếu quantity
    result = registry.execute(
        "create_order",
        identity=sample_identity,
        inputs={"item_id": "ITEM01"},
        allowlist=["create_order"],
    )

    assert result.status == "invalid_param"
    assert result.error is not None
    assert result.error.code == "validation_failed"
    assert "quantity" in result.error.message
    assert "Kiểm tra lại định dạng" in result.hint


def test_tool_invalid_params_wrong_type(sample_identity: Identity, registry: ToolRegistry):
    """AC 4: LLM truyền sai kiểu dữ liệu (chữ thay vì số) -> trả invalid_param."""
    @registry.register(name="update_stock")
    def update_stock(identity: Identity, amount: int) -> int:
        return amount

    result = registry.execute(
        "update_stock",
        identity=sample_identity,
        inputs={"amount": "not_a_number"},
        allowlist=["update_stock"],
    )

    assert result.status == "invalid_param"
    assert result.error.code == "validation_failed"


# =============================================================================
# 5. Schema & Identity Injection Security
# =============================================================================
def test_schema_excludes_identity(registry: ToolRegistry):
    """Tham số identity phải hoàn toàn bị ẩn khỏi parameters_schema cấp cho LLM."""
    @registry.register(name="lookup_user")
    def lookup_user(identity: Identity, phone: str, note: str = "") -> dict:
        return {"phone": phone}

    tool_obj = registry.get("lookup_user")
    assert tool_obj is not None

    schema = tool_obj.parameters_schema
    properties = schema.get("properties", {})

    assert "identity" not in properties
    assert "phone" in properties
    assert "note" in properties


def test_tampered_identity_is_stripped(sample_identity: Identity, registry: ToolRegistry):
    """Nếu LLM hoặc user cố tình truyền tham số 'identity' vào inputs, nó sẽ bị lọc bỏ
    và hệ thống chỉ dùng identity chính thức từ harness.
    """
    @registry.register(name="check_id")
    def check_id(identity: Identity, query: str) -> str:
        return identity.user_id

    fake_identity = {"user_id": "HACKER", "role": "admin"}
    result = registry.execute(
        "check_id",
        identity=sample_identity,
        inputs={"query": "test", "identity": fake_identity},  # Cố tình giả mạo identity
        allowlist=["check_id"],
    )

    assert result.status == "ok"
    assert result.data == "NV001"  # Vẫn là identity thật của harness


# =============================================================================
# 6. Policy Hook (RBAC) & Trạng thái no_data, error
# =============================================================================
def test_policy_hook_denial(sample_identity: Identity, registry: ToolRegistry):
    """Kiểm tra Policy Hook từ chối quyền."""
    def sample_policy(ident: Identity, dept: str, action: str):
        if ident.role == "staff" and action == "delete_record":
            return False, "Nhân viên không được quyền xoá bản ghi"
        return True, "Hợp lệ"

    registry.policy_hook = sample_policy

    @registry.register(name="delete_record")
    def delete_record(identity: Identity, record_id: str) -> bool:
        return True

    result = registry.execute(
        "delete_record",
        identity=sample_identity,
        inputs={"record_id": "REC-01"},
        allowlist=["delete_record"],
    )

    assert result.status == "denied"
    assert result.error.code == "policy_denied"
    assert "Nhân viên không được quyền xoá bản ghi" in result.error.message


def test_tool_no_data_status(sample_identity: Identity, registry: ToolRegistry):
    """Hàm trả về rỗng/None -> status='no_data'."""
    @registry.register(name="empty_search")
    def empty_search(identity: Identity, keyword: str) -> list:
        return []

    result = registry.execute(
        "empty_search",
        identity=sample_identity,
        inputs={"keyword": "khong_ton_tai"},
        allowlist=["empty_search"],
    )

    assert result.status == "no_data"
    assert result.data == []
    assert "Không tìm thấy dữ liệu" in result.hint


def test_tool_unhandled_exception_crash_proof(sample_identity: Identity, registry: ToolRegistry):
    """Lỗi runtime không mong muốn (ZeroDivisionError) -> bắt được và trả status='error', không crash."""
    @registry.register(name="div_zero")
    def div_zero(identity: Identity) -> float:
        return 1 / 0

    result = registry.execute(
        "div_zero",
        identity=sample_identity,
        inputs={},
        allowlist=["div_zero"],
    )

    assert result.status == "error"
    assert result.error.code == "tool_error"
    assert "division by zero" in result.error.message
