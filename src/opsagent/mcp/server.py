"""Khung MCP server dùng chung cho các hệ thống giả lập (hr_mcp, ledger_mcp, inventory_mcp, crm_mcp).

Quy ước (contracts §6):
- Tham số đầu của mọi tool là `identity` (dict theo `Identity`), do harness gắn, không do model điền.
- Tham số `run_id` cũng do harness gắn, để server ghi trace/audit đúng run.
- Server tự kiểm policy trong handler trước khi chạy (tầng 2 của UC-09).
- Lỗi trả về dạng `{"error": ErrorInfo}`, không ném exception thô qua giao thức.

Một server mới chỉ cần viết các hàm handler có type hint rồi gọi `build_server`.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterable
from typing import Any

from mcp.server.mcpserver import MCPServer

log = logging.getLogger(__name__)


def error(code: str, message: str, retryable: bool = False) -> dict:
    """Dựng kết quả lỗi theo `ErrorInfo` của contracts."""
    return {"error": {"code": code, "message": message, "retryable": retryable}}


def safe_tool(fn: Callable[..., dict]) -> Callable[..., dict]:
    """Bọc handler: mọi exception đổi thành `ErrorInfo`, không lộ traceback ra client."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict:
        try:
            result = fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - biên giới tool, chỉ trả lỗi an toàn
            log.exception("MCP tool %s failed", fn.__name__)
            return error("tool_error", "Tool failed on the server; no data was inferred")
        if not isinstance(result, dict):
            return error("internal", "Tool returned a non-object result")
        return result

    return wrapper


def build_server(name: str, tools: Iterable[Callable[..., dict]], instructions: str | None = None) -> MCPServer:
    """Tạo MCPServer từ danh sách handler; tên tool = tên hàm, mô tả = docstring (tiếng Anh, model đọc)."""
    server = MCPServer(name, instructions=instructions)
    for fn in tools:
        server.tool(name=fn.__name__, description=(fn.__doc__ or "").strip() or None)(safe_tool(fn))
    return server
