"""Mỗi tool call sinh đúng 1 dòng trace và 1 dòng audit (contracts §6, §7).

Tool registry bọc lời gọi tool bằng `traced_tool_call`; quyết định allow / deny do policy
đưa ra trước đó. Dòng audit ghi ngay lúc vào (quyết định đã có, kể cả khi tool sau đó lỗi);
dòng trace ghi lúc kết thúc để có thời gian chạy và kết quả.
Audit đi trước có chủ ý: quyết định phải có dấu vết ngay cả khi tiến trình chết giữa chừng;
ngược lại, trace ghi lỗi vẫn nằm trong `finally` nên không mất khi tool ném exception.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from opsagent.core.trace import Span, Tracer
from opsagent.policy import audit


class ToolDenied(Exception):
    """Policy từ chối tool call; tool không được chạy."""


@contextmanager
def traced_tool_call(
    tracer: Tracer,
    *,
    tool: str,
    resource: str,
    action: str,
    agent: str | None,
    decision: str = "allow",
    reason: str = "",
    input: Any = None,
    kind: str = "tool",
    run_id: str | None = None,
    user_id: str | None = None,
    audit_path: Path | str | None = None,
) -> Iterator[Span]:
    """`run_id` / `user_id` lấy từ `ToolContext` của registry; mặc định lấy từ tracer.

    `audit_path` chỉ để test trỏ sang file khác; chạy thật luôn ghi vào audit chung.
    """
    run_id = run_id or tracer.run_id
    user_id = user_id if user_id is not None else tracer.user_id
    audit.append(
        run_id=run_id,
        user_id=user_id,
        agent=agent,
        tool=tool,
        resource=resource,
        action=action,
        decision=decision,
        reason=reason,
        path=audit_path,
    )
    # deny là quyết định của policy: span kind "policy", lý do nằm ở output.error (ToolDenied: ...)
    span_kind = kind if decision == "allow" else "policy"
    with tracer.timed(
        span_kind, tool, agent=agent, input=input, run_id=run_id, user_id=user_id
    ) as span:
        if decision != "allow":
            raise ToolDenied(reason or f"{tool} bị từ chối")
        yield span
