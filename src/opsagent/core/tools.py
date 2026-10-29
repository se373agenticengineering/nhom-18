"""Tool Registry - Quản lý đăng ký, bảo mật danh tính, kiểm quyền và thực thi Tool.

Tuân thủ yêu cầu Issue #17 và contracts.md §6:
- Mỗi Tool là hàm Python có schema Pydantic rõ ràng.
- Harness tự động chèn `identity: Identity`, LLM không được truyền danh tính.
- Kiểm tra quyền (allowlist của agent + hook `policy.check(identity, dept, action)`).
- Timeout 10 giây (mặc định), tự động retry tối đa 2 lần với lỗi `retryable`.
- Kết quả chuẩn hoá 5 trạng thái: `ok`, `no_data`, `invalid_param`, `denied`, `error`, kèm `hint`.
- Không bao giờ trả về chuỗi rỗng hay ném lỗi thô (crash-proof).
- Hỗ trợ hook ghi Trace và Audit.
"""

from __future__ import annotations

import concurrent.futures
import inspect
import time
from typing import Any, Callable, Literal, TypeVar
from functools import wraps

from pydantic import BaseModel, Field, create_model, ValidationError

from opsagent.core.schemas import ErrorCode, ErrorInfo, Identity

ToolStatus = Literal["ok", "no_data", "invalid_param", "denied", "error"]


class ToolResult(BaseModel):
    """Kết quả trả về chuẩn hoá của mọi Tool trong hệ thống."""

    tool_name: str
    status: ToolStatus
    data: Any = None
    error: ErrorInfo | None = None
    hint: str = ""
    duration_ms: int = Field(default=0, ge=0)
    retry_count: int = Field(default=0, ge=0)

    def is_success(self) -> bool:
        return self.status == "ok"


class RetryableToolError(Exception):
    """Lỗi có thể thử lại được (ví dụ timeout, mất mạng tạm thời)."""
    pass


# Kiểu callback cho kiểm tra Policy: policy_hook(identity, dept, action) -> (bool, reason)
PolicyHook = Callable[[Identity, str, str], tuple[bool, str] | bool]
TraceHook = Callable[[dict[str, Any]], None]


class Tool:
    """Đại diện cho một Tool được đăng ký trong hệ thống."""

    def __init__(
        self,
        func: Callable[..., Any],
        name: str | None = None,
        description: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
    ):
        self.func = func
        self.name = name or func.__name__
        self.description = description or (func.__doc__ or "").strip()
        self.timeout = timeout
        self.max_retries = max_retries

        # Trích xuất schema tham số (loại bỏ tham số 'identity')
        self._param_model, self._has_identity = self._create_param_model()

    def _create_param_model(self) -> tuple[type[BaseModel], bool]:
        """Tạo Pydantic model từ chữ ký hàm, tự động tách tham số identity."""
        sig = inspect.signature(self.func)
        fields: dict[str, Any] = {}
        has_identity = False

        for param_name, param in sig.parameters.items():
            if param_name == "identity":
                has_identity = True
                continue

            param_type = param.annotation if param.annotation != inspect.Parameter.empty else Any
            default_val = param.default if param.default != inspect.Parameter.empty else ...
            fields[param_name] = (param_type, default_val)

        model = create_model(f"{self.name}Params", **fields)
        return model, has_identity

    @property
    def parameters_schema(self) -> dict[str, Any]:
        """Schema tham số (JSON Schema) công khai cho LLM (không lộ identity)."""
        return self._param_model.model_json_schema()

    def run(
        self,
        identity: Identity,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
        policy_hook: PolicyHook | None = None,
        trace_hook: TraceHook | None = None,
    ) -> ToolResult:
        """Thực thi tool với đầy đủ các chốt chặn kiểm quyền, timeout, retry và format kết quả."""
        start_time = time.perf_counter()
        raw_inputs = inputs or {}
        dept = agent_dept or identity.department

        # -------------------------------------------------------------
        # 1. Chốt chặn Allowlist của Agent
        # -------------------------------------------------------------
        if allowlist is not None:
            # Cho phép kiểm tra cả tên đầy đủ (ledger_mcp.get_po) lẫn tên ngắn (get_po)
            short_name = self.name.split(".")[-1]
            if self.name not in allowlist and short_name not in allowlist:
                dur = int((time.perf_counter() - start_time) * 1000)
                return ToolResult(
                    tool_name=self.name,
                    status="denied",
                    error=ErrorInfo(
                        code="policy_denied",
                        message=f"Tool '{self.name}' không nằm trong allowlist của agent '{dept}'",
                        retryable=False,
                    ),
                    hint=f"Agent '{dept}' không được cấp quyền gọi tool này. Vui lòng kiểm tra lại agent.yaml.",
                    duration_ms=dur,
                )

        # -------------------------------------------------------------
        # 2. Chốt chặn Policy Hook (RBAC)
        # -------------------------------------------------------------
        if policy_hook is not None:
            check_res = policy_hook(identity, dept, self.name)
            is_allowed = check_res[0] if isinstance(check_res, tuple) else bool(check_res)
            reason = check_res[1] if isinstance(check_res, tuple) else "Không đủ quyền theo chính sách"

            if not is_allowed:
                dur = int((time.perf_counter() - start_time) * 1000)
                return ToolResult(
                    tool_name=self.name,
                    status="denied",
                    error=ErrorInfo(
                        code="policy_denied",
                        message=f"Bị từ chối bởi policy: {reason}",
                        retryable=False,
                    ),
                    hint=f"Người dùng '{identity.user_id}' ({identity.role}) không được phép thực hiện thao tác '{self.name}'.",
                    duration_ms=dur,
                )

        # -------------------------------------------------------------
        # 3. Chốt chặn Validate tham số đầu vào (Chống LLM truyền sai)
        # -------------------------------------------------------------
        try:
            # Lọc bỏ trường 'identity' nếu LLM cố tình truyền vào (chống giả mạo)
            cleaned_inputs = {k: v for k, v in raw_inputs.items() if k != "identity"}
            validated_params = self._param_model.model_validate(cleaned_inputs)
            call_kwargs = validated_params.model_dump()
        except ValidationError as e:
            dur = int((time.perf_counter() - start_time) * 1000)
            return ToolResult(
                tool_name=self.name,
                status="invalid_param",
                error=ErrorInfo(
                    code="validation_failed",
                    message=f"Tham số không hợp lệ: {e}",
                    retryable=False,
                ),
                hint=f"Kiểm tra lại định dạng và kiểu dữ liệu của tham số truyền vào: {e.errors()}",
                duration_ms=dur,
            )

        # Gắn tham số identity tự động từ harness
        if self._has_identity:
            call_kwargs["identity"] = identity

        # -------------------------------------------------------------
        # 4. Thực thi kèm Timeout (10s) và Vòng lặp Retry (tối đa 2 lần)
        # -------------------------------------------------------------
        retry_count = 0
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            retry_count = attempt
            try:
                # Thực thi trong ThreadPool để kiểm soát Timeout
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(self.func, **call_kwargs)
                    output = future.result(timeout=self.timeout)

                # Thành công! Kiểm tra xem có dữ liệu hay rỗng (no_data)
                dur = int((time.perf_counter() - start_time) * 1000)
                status: ToolStatus = "ok"
                hint_msg = "Thực thi thành công."

                if output is None or output == "" or output == [] or output == {}:
                    status = "no_data"
                    hint_msg = "Không tìm thấy dữ liệu phù hợp với điều kiện tra cứu."

                result = ToolResult(
                    tool_name=self.name,
                    status=status,
                    data=output,
                    hint=hint_msg,
                    duration_ms=dur,
                    retry_count=retry_count,
                )

                if trace_hook:
                    trace_hook({"tool": self.name, "status": status, "duration_ms": dur})
                return result

            except concurrent.futures.TimeoutError:
                last_error = RetryableToolError(f"Tool '{self.name}' bị timeout sau {self.timeout} giây")
                # Thử lại nếu còn lượt retry
                if attempt < self.max_retries:
                    continue

            except RetryableToolError as re_err:
                last_error = re_err
                if attempt < self.max_retries:
                    continue

            except Exception as e:
                # Lỗi không thể retry (unhandled exception) -> Dừng ngay, bắt lỗi không để crash
                last_error = e
                break

        # -------------------------------------------------------------
        # 5. Xử lý khi gặp lỗi hoặc hết lượt Retry
        # -------------------------------------------------------------
        dur = int((time.perf_counter() - start_time) * 1000)
        is_timeout = isinstance(last_error, RetryableToolError) and "timeout" in str(last_error).lower()
        err_code: ErrorCode = "tool_timeout" if is_timeout else "tool_error"
        hint_text = (
            f"Tool bị quá thời gian {self.timeout}s sau {self.max_retries} lần thử. Hệ thống bận hoặc dịch vụ không phản hồi."
            if is_timeout
            else f"Lỗi thực thi: {str(last_error)}. Vui lòng kiểm tra lại tham số hoặc cơ sở dữ liệu."
        )

        result = ToolResult(
            tool_name=self.name,
            status="error",
            data=None,
            error=ErrorInfo(
                code=err_code,
                message=str(last_error),
                retryable=is_timeout,
            ),
            hint=hint_text,
            duration_ms=dur,
            retry_count=retry_count,
        )

        if trace_hook:
            trace_hook({"tool": self.name, "status": "error", "error": str(last_error), "duration_ms": dur})

        return result


class ToolRegistry:
    """Kho lưu trữ và quản lý tập trung toàn bộ các Tool trong hệ thống."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.policy_hook: PolicyHook | None = None
        self.trace_hook: TraceHook | None = None

    def register(
        self,
        func: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
    ) -> Any:
        """Decorator hoặc hàm đăng ký tool vào registry."""
        def decorator(f: Callable[..., Any]) -> Tool:
            tool_obj = Tool(
                func=f,
                name=name or f.__name__,
                description=description,
                timeout=timeout,
                max_retries=max_retries,
            )
            self._tools[tool_obj.name] = tool_obj
            return tool_obj

        if func is None:
            return decorator
        return decorator(func)

    def get(self, name: str) -> Tool | None:
        """Lấy tool theo tên."""
        return self._tools.get(name)

    def list_tools(self) -> list[str]:
        """Danh sách tên các tool đã đăng ký."""
        return sorted(list(self._tools.keys()))

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]:
        """Lấy danh sách JSON schema của các tool mà agent được phép gọi."""
        schemas = []
        for name in allowlist:
            tool = self._tools.get(name) or self._tools.get(name.split(".")[-1])
            if tool:
                schemas.append({
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_schema,
                })
        return schemas

    def execute(
        self,
        tool_name: str,
        identity: Identity,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
    ) -> ToolResult:
        """Thực thi tool theo tên kèm đầy đủ kiểm soát an toàn."""
        tool = self._tools.get(tool_name) or self._tools.get(tool_name.split(".")[-1])
        if not tool:
            return ToolResult(
                tool_name=tool_name,
                status="error",
                error=ErrorInfo(
                    code="not_found",
                    message=f"Không tìm thấy tool '{tool_name}' trong registry.",
                    retryable=False,
                ),
                hint=f"Tool '{tool_name}' chưa được đăng ký. Danh sách tool có sẵn: {self.list_tools()}",
            )

        return tool.run(
            identity=identity,
            inputs=inputs,
            agent_dept=agent_dept,
            allowlist=allowlist,
            policy_hook=self.policy_hook,
            trace_hook=self.trace_hook,
        )


# Registry dùng chung cho toàn bộ dự án
default_registry = ToolRegistry()
tool = default_registry.register
