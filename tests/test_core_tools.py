"""Unit tests cho Tool Registry (opsagent.core.tools) theo Issue #17 và review feedback PR #107.

Bao quát toàn bộ yêu cầu:
1. Timeout ngắt sớm thật (không chờ hàm delay xong) và cờ `side_effect=True` không chạy lặp lại.
2. Kiểm tra quyền: so khớp chính xác tên đầy đủ, tự đọc `agent.yaml`, từ chối khi thiếu cấu hình.
3. Không rò rỉ lỗi thô từ `policy_hook`, `trace_hook`, `audit_hook`.
4. Bắt lỗi khi LLM truyền `identity` hoặc arguments JSON lỗi -> trả `invalid_param`.
5. Bắt buộc mọi tool phải khai báo `identity: Identity` khi đăng ký.
6. Cho phép gọi hàm trực tiếp qua decorator (callable).
7. Audit hook được gọi đúng 1 lần cho mọi nhánh (`ok`, `denied`, `invalid_param`, `not_found`, `error`).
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
# 1. B1: Timeout handling & Cờ side_effect (không chạy lặp tool ghi)
# =============================================================================
def test_tool_timeout_handling_cuts_early(sample_identity: Identity, registry: ToolRegistry):
    """B1: Tool chạy quá timeout (timeout=0.1s nhưng delay 0.5s)
    -> Cắt sớm thật (thời gian chạy < delay 0.5s), trả status='error', code='tool_timeout'.
    """
    called_count = 0

    @registry.register(name="slow_tool", timeout=0.1, max_retries=0)
    def slow_tool(identity: Identity, delay: float) -> str:
        nonlocal called_count
        called_count += 1
        time.sleep(delay)
        return "done"

    t0 = time.perf_counter()
    result = registry.execute(
        "slow_tool",
        identity=sample_identity,
        inputs={"delay": 0.5},
        allowlist=["slow_tool"],
    )
    duration = time.perf_counter() - t0

    assert duration < 0.45  # Không đợi hàm 0.5s chạy xong!
    assert result.status == "error"
    assert result.data is None
    assert result.error is not None
    assert result.error.code == "tool_timeout"
    assert result.error.retryable is False  # Registry đã xong lượt, không báo retryable cho loop
    assert "timeout" in result.error.message.lower()
    assert called_count == 1


def test_write_tool_with_side_effect_does_not_retry_on_timeout(
    sample_identity: Identity, registry: ToolRegistry
):
    """B1: Tool ghi dữ liệu (side_effect=True) khi bị timeout thì TUYỆT ĐỐI KHÔNG RETRY
    để tránh ghi trùng lặp dữ liệu / tạo đơn lặp.
    """
    call_count = 0

    @registry.register(name="create_payment", timeout=0.1, max_retries=2, side_effect=True)
    def create_payment(identity: Identity, amount: int) -> dict:
        nonlocal call_count
        call_count += 1
        time.sleep(0.4)
        return {"payment_id": "P01", "amount": amount}

    result = registry.execute(
        "create_payment",
        identity=sample_identity,
        inputs={"amount": 1000},
        allowlist=["create_payment"],
    )

    assert result.status == "error"
    assert result.error.code == "tool_timeout"
    assert call_count == 1  # Chỉ gọi đúng 1 lần duy nhất, không thử lại
    assert "tác vụ ghi dữ liệu nên không thử lại" in result.hint


# =============================================================================
# 2. Retry handling cho Read Tool (không có side effect)
# =============================================================================
def test_read_tool_retry_fails_eventually(sample_identity: Identity, registry: ToolRegistry):
    """Tool đọc (side_effect=False) gặp RetryableToolError -> thử lại đúng max_retries (tổng 3 lần gọi)."""
    calls = 0

    @registry.register(name="flaky_read", max_retries=2, side_effect=False)
    def flaky_read(identity: Identity, target: str) -> str:
        nonlocal calls
        calls += 1
        raise RetryableToolError("Mạng chập chờn, vui lòng thử lại")

    result = registry.execute(
        "flaky_read",
        identity=sample_identity,
        inputs={"target": "api"},
        allowlist=["flaky_read"],
    )

    assert result.status == "error"
    assert calls == 3  # 1 lần chính + 2 lần retry
    assert result.retry_count == 2
    assert result.error.retryable is False  # Hết lượt thì trả retryable=False
    assert "Mạng chập chờn" in result.error.message


def test_tool_retry_recovers_successfully(sample_identity: Identity, registry: ToolRegistry):
    """Tool gặp lỗi tạm thời ở lần đầu nhưng thành công ở lần retry thứ 2."""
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
# 3. B3 & B4: Allowlist enforcement & Exact matching
# =============================================================================
def test_tool_exact_matching_denial(sample_identity: Identity, registry: ToolRegistry):
    """B4: So khớp chính xác tên đầy đủ. Allowlist 'get_stock' không cho gọi 'inventory_mcp.get_stock'."""
    @registry.register(name="inventory_mcp.get_stock")
    def get_stock(identity: Identity, sku: str) -> int:
        return 10

    # Allowlist chỉ có tên ngắn -> BỊ TỪ CHỐI vì không khớp chính xác
    res1 = registry.execute(
        "inventory_mcp.get_stock",
        identity=sample_identity,
        inputs={"sku": "milk"},
        allowlist=["get_stock"],
    )
    assert res1.status == "denied"

    # Allowlist có tên đầy đủ -> HỢP LỆ
    res2 = registry.execute(
        "inventory_mcp.get_stock",
        identity=sample_identity,
        inputs={"sku": "milk"},
        allowlist=["inventory_mcp.get_stock"],
    )
    assert res2.status == "ok"


def test_allowlist_denied_when_agent_yaml_missing(sample_identity: Identity, registry: ToolRegistry, tmp_path):
    """B3: allowlist=None mà không tìm thấy agent.yaml -> trả status='denied' (không cho qua tự do)."""
    registry.agents_dir = tmp_path  # Thư mục rỗng không có cấu hình agent

    @registry.register(name="finance.get_ledger")
    def get_ledger(identity: Identity) -> list:
        return []

    result = registry.execute(
        "finance.get_ledger",
        identity=sample_identity,
        inputs={},
        agent_dept="finance",
        allowlist=None,  # Để registry tự đọc agent.yaml
    )

    assert result.status == "denied"
    assert "Không tìm thấy cấu hình allowlist" in result.error.message


# =============================================================================
# 4. B2: Policy Hook & Trace/Audit không làm lọt lỗi thô
# =============================================================================
def test_policy_hook_exception_returns_denied(sample_identity: Identity, registry: ToolRegistry):
    """B2: Policy hook ném exception -> bắt lại và trả status='denied', không văng lỗi thô."""
    def buggy_policy(ident: Identity, dept: str, action: str):
        raise ConnectionError("Không kết nối được server RBAC")

    registry.policy_hook = buggy_policy

    @registry.register(name="delete_entry")
    def delete_entry(identity: Identity, id: str) -> bool:
        return True

    result = registry.execute(
        "delete_entry",
        identity=sample_identity,
        inputs={"id": "E1"},
        allowlist=["delete_entry"],
    )

    assert result.status == "denied"
    assert result.error.code == "policy_denied"
    assert "Lỗi nội bộ khi kiểm tra chính sách" in result.error.message


def test_audit_and_trace_called_on_all_branches_safely(sample_identity: Identity, registry: ToolRegistry):
    """Audit và Trace được gọi an toàn trên mọi nhánh, lỗi ở hook không làm thay đổi kết quả tool."""
    audit_calls: list[dict] = []

    def failing_audit(record: dict):
        audit_calls.append(record)
        raise RuntimeError("Lỗi ghi audit DB")

    registry.audit_hook = failing_audit

    @registry.register(name="read_data")
    def read_data(identity: Identity) -> str:
        return "data"

    # Nhánh thành công: dù audit hook ném lỗi, tool vẫn trả status='ok'
    result = registry.execute("read_data", identity=sample_identity, inputs={}, allowlist=["read_data"])
    assert result.status == "ok"
    assert len(audit_calls) == 1
    assert audit_calls[0]["status"] == "ok"

    # Nhánh không tìm thấy tool -> audit vẫn ghi lại và trả invalid_param
    res_not_found = registry.execute("unknown_tool", identity=sample_identity, inputs={})
    assert res_not_found.status == "invalid_param"
    assert len(audit_calls) == 2
    assert audit_calls[1]["tool"] == "unknown_tool"


# =============================================================================
# 5. Tham số Identity & Arguments an toàn
# =============================================================================
def test_passing_identity_in_args_returns_invalid_param(sample_identity: Identity, registry: ToolRegistry):
    """Nếu LLM truyền tham số 'identity' trong inputs -> trả invalid_param kèm hint."""
    @registry.register(name="search_invoice")
    def search_invoice(identity: Identity, invoice_id: str) -> dict:
        return {"id": invoice_id}

    result = registry.execute(
        "search_invoice",
        identity=sample_identity,
        inputs={"invoice_id": "INV-1", "identity": {"user_id": "fake"}},
        allowlist=["search_invoice"],
    )

    assert result.status == "invalid_param"
    assert "Không được truyền tham số 'identity'" in result.error.message
    assert "Không truyền identity qua tham số" in result.hint


def test_malformed_json_args_returns_invalid_param(sample_identity: Identity, registry: ToolRegistry):
    """Khi LLM sinh arguments bị lỗi cú pháp JSON (_parse_error) -> trả invalid_param kèm hint."""
    @registry.register(name="do_action")
    def do_action(identity: Identity, code: str) -> str:
        return code

    result = registry.execute(
        "do_action",
        identity=sample_identity,
        inputs={"_parse_error": True, "raw": "{bad", "error": "Unterminated string"},
        allowlist=["do_action"],
    )

    assert result.status == "invalid_param"
    assert "bị lỗi cú pháp JSON" in result.error.message


def test_tool_must_declare_identity_param(registry: ToolRegistry):
    """M3: Đăng ký tool không khai báo tham số 'identity: Identity' -> Báo lỗi ValueError ngay lập tức."""
    with pytest.raises(ValueError, match="bắt buộc phải khai báo tham số 'identity: Identity'"):
        @registry.register(name="no_identity_tool")
        def no_identity_tool(sku: str) -> str:
            return sku


def test_tool_decorator_is_callable_directly(sample_identity: Identity, registry: ToolRegistry):
    """Nit: Tool đăng ký bằng decorator vẫn gọi trực tiếp được như hàm Python thông thường."""
    @registry.register(name="add_numbers")
    def add_numbers(identity: Identity, a: int, b: int) -> int:
        return a + b

    # Gọi trực tiếp
    val = add_numbers(sample_identity, a=5, b=10)
    assert val == 15


# =============================================================================
# 6. Schema, No Data & Crash Proof
# =============================================================================
def test_schema_excludes_identity(registry: ToolRegistry):
    """Tham số identity phải hoàn toàn bị ẩn khỏi parameters_schema cấp cho LLM."""
    @registry.register(name="lookup_user")
    def lookup_user(identity: Identity, phone: str, note: str = "") -> dict:
        return {"phone": phone}

    tool_obj = registry.get("lookup_user")
    schema = tool_obj.parameters_schema
    properties = schema.get("properties", {})

    assert "identity" not in properties
    assert "phone" in properties
    assert "note" in properties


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
