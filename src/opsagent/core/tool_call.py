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
    audit_path: Path | str | None = None,
) -> Iterator[Span]:
    audit.append(
        run_id=tracer.run_id,
        user_id=tracer.user_id,
        agent=agent,
        tool=tool,
        resource=resource,
        action=action,
        decision=decision,
        reason=reason,
        path=audit_path,
    )
    with tracer.timed(kind, tool, agent=agent, input=input) as span:
        if decision != "allow":
            span.set_output({"denied": reason})
            raise ToolDenied(reason or f"{tool} bị từ chối")
        yield span
