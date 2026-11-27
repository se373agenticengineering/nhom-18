"""MCP server tự viết cho các hệ thống giả lập (contracts §6) và client đồng bộ cho harness."""

from .client import MCPClient, parse_result, stdio_params
from .server import build_server, error, safe_tool

__all__ = ["MCPClient", "build_server", "error", "parse_result", "safe_tool", "stdio_params"]
