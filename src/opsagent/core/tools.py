"""Tool Registry - Quản lý đăng ký, bảo mật danh tính, kiểm quyền và thực thi Tool.

Tuân thủ yêu cầu Issue #17 và contracts.md §6:
- Mỗi Tool bắt buộc nhận tham số `identity: Identity`.
- Harness tự động chèn `identity: Identity`, nếu LLM truyền identity qua args sẽ báo `invalid_param`.
- Kiểm tra quyền: so khớp chính xác tên đầy đủ, tự đọc `agents/<dept>/agent.yaml`.
- Bắt buộc phải có `agent_dept` để xác định phòng ban của agent thực thi (không lấy phòng ban người dùng thay thế).
- Tham số `allowlist` từ bên gọi không được quyền ghi đè hay nới rộng quyền so với `agent.yaml`.
- Timeout thực tế (không chờ hàm treo) và cờ `side_effect`: tool ghi không được retry khi timeout.
  Hint cho tool ghi khi timeout nêu rõ "hành động có thể đã được thực hiện".
- Kết quả chuẩn hoá 5 trạng thái từ `core/schemas.py`: `ok`, `no_data`, `invalid_param`, `denied`, `error`.
- Bắt lỗi an toàn, không rò rỉ exception thô từ policy hay trace/audit.
- Audit được gọi đúng 1 lần cho mọi nhánh (kể cả denied, invalid_param, not_found).
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import inspect
import time
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError, create_model

from opsagent.core.schemas import (
    ErrorCode,
    ErrorInfo,
    Identity,
    ToolResult,
    ToolStatus,
)

# Executor dùng chung để timeout ngắt sớm thật, không bị chặn bởi shutdown(wait=True)
_TOOL_EXECUTOR = concurrent.futures.ThreadPoolExecutor(thread_name_prefix="tool_worker")

# Kiểu callback cho kiểm tra Policy và Audit / Trace
PolicyHook = Callable[[Identity, str, str], tuple[bool, str] | bool]
AuditHook = Callable[[dict[str, Any]], None]
TraceHook = Callable[[dict[str, Any]], None]


class RetryableToolError(Exception):
    """Lỗi có thể thử lại được (ví dụ timeout ở tool đọc, mất mạng tạm thời)."""

    pass


def load_agent_tools(dept: str, base_dir: Path | str | None = None) -> tuple[list[str] | None, str | None]:
    """Đọc danh sách tool (allowlist) từ file agents/<dept>/agent.yaml.

    Trả về tuple: (danh_sách_tool, thông_báo_lỗi)
    - (list, None): Đọc file thành công.
    - (None, None): File không tồn tại.
    - (None, error_str): File có lỗi cú pháp YAML.
    """
    root = Path(base_dir) if base_dir else Path("agents")
    config_file = root / dept / "agent.yaml"
    if not config_file.is_file():
        return None, None

    try:
        import yaml

        with open(config_file, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
            tools = data.get("tools")
            return (list(tools) if isinstance(tools, list) else []), None
    except Exception as e:
        return None, str(e)


class Tool:
    """Đại diện cho một Tool được đăng ký trong hệ thống."""

    def __init__(
        self,
        func: Callable[..., Any],
        name: str | None = None,
        description: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
        side_effect: bool = False,
    ):
        self.func = func
        self.name = name or func.__name__
        self.description = description or (func.__doc__ or "").strip()
        self.timeout = timeout
        self.max_retries = max_retries
        self.side_effect = side_effect

        # Trích xuất schema tham số (bắt buộc phải có 'identity')
        self._param_model, self._has_identity = self._create_param_model()
        if not self._has_identity:
            raise ValueError(
                f"Tool '{self.name}' bắt buộc phải khai báo tham số 'identity: Identity' theo contracts §6."
            )

        # Bảo lưu metadata của hàm gốc
        wraps(func)(self)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Cho phép gọi Tool trực tiếp như hàm Python thông thường."""
        return self.func(*args, **kwargs)

    def _create_param_model(self) -> tuple[type[BaseModel], bool]:
        """Tạo Pydantic model từ chữ ký hàm, tự động tách tham số identity khỏi schema công khai."""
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

    def _safe_notify(
        self,
        audit_hook: AuditHook | None,
        trace_hook: TraceHook | None,
        result: ToolResult,
        identity: Identity,
        dept: str,
    ) -> None:
        """Bọc riêng biệt việc ghi audit và trace, lỗi ở đây tuyệt đối không làm thay đổi kết quả tool."""
        record = {
            "tool": self.name,
            "status": result.status,
            "user_id": identity.user_id,
            "dept": dept,
            "duration_ms": result.duration_ms,
            "retry_count": result.retry_count,
            "error": result.error.message if result.error else None,
        }
        if audit_hook:
            try:
                audit_hook(record)
            except Exception:
                pass

        if trace_hook:
            try:
                trace_hook(record)
            except Exception:
                pass

    def run(
        self,
        identity: Identity,
        inputs: dict[str, Any] | None = None,
        agent_dept: str | None = None,
        allowlist: list[str] | None = None,
        policy_hook: PolicyHook | None = None,
        audit_hook: AuditHook | None = None,
        trace_hook: TraceHook | None = None,
        agents_dir: Path | str | None = None,
    ) -> ToolResult:
        """Thực thi tool với đầy đủ chốt chặn kiểm quyền, timeout, retry và crash-proofing."""
        start_time = time.perf_counter()
        raw_inputs = dict(inputs or {})

        # -------------------------------------------------------------
        # 1. Kiểm tra tham số bất thường (Identity leak hoặc JSON lỗi)
        # -------------------------------------------------------------
        if "_parse_error" in raw_inputs:
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="invalid_param",
                error=ErrorInfo(
                    code="validation_failed",
                    message=f"Tham số gọi tool '{self.name}' bị lỗi cú pháp JSON: {raw_inputs.get('error')}",
                    retryable=False,
                ),
                hint="Chuỗi JSON arguments từ LLM bị lỗi cú pháp. Vui lòng định dạng lại chuỗi JSON hợp lệ.",
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept=agent_dept or "unknown")
            return res

        if "identity" in raw_inputs:
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="invalid_param",
                error=ErrorInfo(
                    code="validation_failed",
                    message="Không được truyền tham số 'identity' trong inputs",
                    retryable=False,
                ),
                hint="Không truyền identity qua tham số, hệ thống tự động gán danh tính người dùng từ phiên làm việc.",
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept=agent_dept or "unknown")
            return res

        # -------------------------------------------------------------
        # 2. Bắt buộc có agent_dept (R3: Không dùng phòng ban người dùng thay thế)
        # -------------------------------------------------------------
        if not agent_dept:
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="denied",
                error=ErrorInfo(
                    code="policy_denied",
                    message="Bắt buộc phải cung cấp 'agent_dept' xác định phòng ban của agent thực thi",
                    retryable=False,
                ),
                hint=(
                    "Thiếu thông tin phòng ban của agent thực thi (agent_dept). "
                    "Hệ thống không dùng phòng ban người dùng để thay thế."
                ),
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept="unknown")
            return res

        dept = agent_dept

        # -------------------------------------------------------------
        # 3. Chốt chặn Allowlist từ agents/<dept>/agent.yaml (R2: Nguồn duy nhất)
        # -------------------------------------------------------------
        yaml_tools, yaml_err = load_agent_tools(dept, base_dir=agents_dir)

        if yaml_err is not None:
            # File agent.yaml bị lỗi cú pháp YAML
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="denied",
                error=ErrorInfo(
                    code="policy_denied",
                    message=f"Lỗi cú pháp trong file cấu hình agents/{dept}/agent.yaml: {yaml_err}",
                    retryable=False,
                ),
                hint=f"File cấu hình agents/{dept}/agent.yaml bị lỗi cú pháp YAML: {yaml_err}.",
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept)
            return res

        if yaml_tools is None:
            # Không tìm thấy file cấu hình agent.yaml -> Từ chối an toàn
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="denied",
                error=ErrorInfo(
                    code="policy_denied",
                    message=(
                        f"Không tìm thấy cấu hình allowlist cho agent phòng ban '{dept}' trong agents/{dept}/agent.yaml"
                    ),
                    retryable=False,
                ),
                hint=(
                    f"Agent '{dept}' chưa có cấu hình allowlist hợp lệ. Yêu cầu kiểm tra lại agents/{dept}/agent.yaml."
                ),
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept)
            return res

        # Bên gọi truyền allowlist chỉ có thể thu hẹp, KHÔNG THỂ ghi đè nới rộng hơn agent.yaml
        effective_allowlist = yaml_tools
        if allowlist is not None:
            effective_allowlist = [t for t in yaml_tools if t in allowlist]

        if self.name not in effective_allowlist:
            dur = int((time.perf_counter() - start_time) * 1000)
            res = ToolResult(
                tool_name=self.name,
                status="denied",
                error=ErrorInfo(
                    code="policy_denied",
                    message=f"Tool '{self.name}' không nằm trong allowlist của agent '{dept}'",
                    retryable=False,
                ),
                hint=f"Agent '{dept}' không được cấp quyền gọi tool '{self.name}'.",
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept)
            return res

        # -------------------------------------------------------------
        # 4. Chốt chặn Policy Hook (Bắt mọi ngoại lệ để không lỗi thô)
        # -------------------------------------------------------------
        if policy_hook is not None:
            try:
                check_res = policy_hook(identity, dept, self.name)
                is_allowed = check_res[0] if isinstance(check_res, tuple) else bool(check_res)
                reason = check_res[1] if isinstance(check_res, tuple) else "Không đủ quyền theo chính sách"
            except Exception as e:
                is_allowed = False
                reason = f"Lỗi nội bộ khi kiểm tra chính sách: {str(e)}"

            if not is_allowed:
                dur = int((time.perf_counter() - start_time) * 1000)
                res = ToolResult(
                    tool_name=self.name,
                    status="denied",
                    error=ErrorInfo(
                        code="policy_denied",
                        message=f"Bị từ chối bởi policy: {reason}",
                        retryable=False,
                    ),
                    hint=(
                        f"Người dùng '{identity.user_id}' ({identity.role}) "
                        f"không được phép thực hiện thao tác '{self.name}'."
                    ),
                    duration_ms=dur,
                )
                self._safe_notify(audit_hook, trace_hook, res, identity, dept)
                return res

        # -------------------------------------------------------------
        # 5. Chốt chặn Validate tham số đầu vào (Rút gọn lỗi Pydantic)
        # -------------------------------------------------------------
        try:
            validated_params = self._param_model.model_validate(raw_inputs)
            call_kwargs = validated_params.model_dump()
        except ValidationError as e:
            dur = int((time.perf_counter() - start_time) * 1000)
            # Rút gọn thành tên field và lỗi dễ hiểu, bỏ URL docs
            field_errors = [f"{err['loc'][-1]}: {err['msg']}" for err in e.errors()]
            err_summary = "; ".join(field_errors)

            res = ToolResult(
                tool_name=self.name,
                status="invalid_param",
                error=ErrorInfo(
                    code="validation_failed",
                    message=f"Tham số không hợp lệ: {err_summary}",
                    retryable=False,
                ),
                hint=f"Kiểm tra lại định dạng và kiểu dữ liệu của tham số: {err_summary}",
                duration_ms=dur,
            )
            self._safe_notify(audit_hook, trace_hook, res, identity, dept)
            return res

        call_kwargs["identity"] = identity

        # -------------------------------------------------------------
        # 6. Thực thi kèm Timeout thực tế và Retry
        # -------------------------------------------------------------
        retry_count = 0
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            retry_count = attempt
            try:
                future = _TOOL_EXECUTOR.submit(contextvars.copy_context().run, self.func, **call_kwargs)
                output = future.result(timeout=self.timeout)

                # Thành công!
                dur = int((time.perf_counter() - start_time) * 1000)
                status: ToolStatus = "ok"
                hint_msg: str | None = None

                if output is None or output == "" or output == [] or output == {}:
                    status = "no_data"
                    hint_msg = "Không tìm thấy dữ liệu phù hợp với điều kiện tra cứu."

                res = ToolResult(
                    tool_name=self.name,
                    status=status,
                    data=output,
                    hint=hint_msg,
                    duration_ms=dur,
                    retry_count=retry_count,
                )
                self._safe_notify(audit_hook, trace_hook, res, identity, dept)
                return res

            except concurrent.futures.TimeoutError:
                last_error = RetryableToolError(f"Tool '{self.name}' bị timeout sau {self.timeout} giây")
                # QUAN TRỌNG: Tool có side effect (ghi dữ liệu) KHÔNG ĐƯỢC RETRY khi timeout
                if self.side_effect:
                    break
                if attempt < self.max_retries:
                    continue

            except RetryableToolError as re_err:
                last_error = re_err
                if attempt < self.max_retries:
                    continue

            except Exception as e:
                # Lỗi không thể retry
                last_error = e
                break

        # -------------------------------------------------------------
        # 7. Xử lý khi gặp lỗi hoặc hết lượt Retry
        # -------------------------------------------------------------
        dur = int((time.perf_counter() - start_time) * 1000)
        is_timeout = isinstance(last_error, RetryableToolError) and "timeout" in str(last_error).lower()
        err_code: ErrorCode = "tool_timeout" if is_timeout else "tool_error"

        if is_timeout:
            if self.side_effect:
                hint_text = (
                    f"Tool bị quá thời gian {self.timeout}s sau {retry_count + 1} lần chạy. "
                    "Hành động có thể đã được thực hiện ở hệ thống đích; "
                    "không tự ý gọi lại để tránh ghi trùng lặp dữ liệu."
                )
            else:
                hint_text = (
                    f"Tool bị quá thời gian {self.timeout}s sau {retry_count + 1} lần chạy. "
                    "Dịch vụ đang bận, vui lòng thử lại sau."
                )
        else:
            hint_text = (
                f"Lỗi thực thi tool: {last_error.__class__.__name__}. "
                "Vui lòng kiểm tra lại tham số đầu vào hoặc quyền hạn trước khi thử lại."
            )

        # Registry đã hết lượt retry -> trả retryable=False để Agent loop không gọi lặp thêm
        res = ToolResult(
            tool_name=self.name,
            status="error",
            data=None,
            error=ErrorInfo(
                code=err_code,
                message=str(last_error),
                retryable=False,
            ),
            hint=hint_text,
            duration_ms=dur,
            retry_count=retry_count,
        )
        self._safe_notify(audit_hook, trace_hook, res, identity, dept)
        return res


class ToolRegistry:
    """Kho lưu trữ và quản lý tập trung toàn bộ các Tool trong hệ thống."""

    def __init__(self, agents_dir: Path | str | None = None, *, policy_hook: PolicyHook | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self.policy_hook: PolicyHook | None = policy_hook
        self.audit_hook: AuditHook | None = None
        self.trace_hook: TraceHook | None = None
        self.agents_dir = agents_dir

    def register(
        self,
        func: Callable[..., Any] | None = None,
        *,
        name: str | None = None,
        description: str | None = None,
        timeout: float = 10.0,
        max_retries: int = 2,
        side_effect: bool = False,
    ) -> Any:
        """Decorator hoặc hàm đăng ký tool vào registry."""

        def decorator(f: Callable[..., Any]) -> Tool:
            tool_obj = Tool(
                func=f,
                name=name or f.__name__,
                description=description,
                timeout=timeout,
                max_retries=max_retries,
                side_effect=side_effect,
            )
            self._tools[tool_obj.name] = tool_obj
            return tool_obj

        if func is None:
            return decorator
        return decorator(func)

    def get(self, name: str) -> Tool | None:
        """Lấy tool theo tên chính xác."""
        return self._tools.get(name)

    def list_tools(self) -> list[str]:
        """Danh sách tên đầy đủ các tool đã đăng ký."""
        return sorted(list(self._tools.keys()))

    def get_schemas_for_agent(self, allowlist: list[str]) -> list[dict[str, Any]]:
        """Lấy danh sách JSON schema của các tool theo allowlist (so khớp chính xác tên đầy đủ)."""
        schemas = []
        for name in allowlist:
            tool = self._tools.get(name)
            if tool:
                schemas.append(
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters_schema,
                    }
                )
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
        tool = self._tools.get(tool_name)
        dept = agent_dept or "unknown"

        if not tool:
            # Không tìm thấy tool -> trả invalid_param kèm hint để LLM sửa tên
            res = ToolResult(
                tool_name=tool_name,
                status="invalid_param",
                error=ErrorInfo(
                    code="not_found",
                    message=f"Không tìm thấy tool '{tool_name}' trong registry.",
                    retryable=False,
                ),
                hint=f"Tên tool '{tool_name}' không tồn tại. Danh sách tool có sẵn: {self.list_tools()}",
            )
            # Ghi audit ngay cả khi tool không tìm thấy
            record = {
                "tool": tool_name,
                "status": res.status,
                "user_id": identity.user_id,
                "dept": dept,
                "duration_ms": 0,
                "retry_count": 0,
                "error": res.error.message if res.error else None,
            }
            if self.audit_hook:
                try:
                    self.audit_hook(record)
                except Exception:
                    pass
            if self.trace_hook:
                try:
                    self.trace_hook(record)
                except Exception:
                    pass
            return res

        return tool.run(
            identity=identity,
            inputs=inputs,
            agent_dept=agent_dept,
            allowlist=allowlist,
            policy_hook=self.policy_hook,
            audit_hook=self.audit_hook,
            trace_hook=self.trace_hook,
            agents_dir=self.agents_dir,
        )


# Registry dùng chung cho toàn bộ dự án
default_registry = ToolRegistry()
tool = default_registry.register
