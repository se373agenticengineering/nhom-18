"""MCP server tự viết cho các hệ thống giả lập (contracts §6) và client đồng bộ cho harness."""

from .client import MCPClient, parse_result, stdio_params
from .crm_mcp import CrmMCPClient
from .inventory_mcp import InventoryMCPClient
from .ledger_mcp import LedgerMCPClient
from .server import build_server, error, safe_tool

__all__ = [
    "CrmMCPClient",
    "InventoryMCPClient",
    "LedgerMCPClient",
    "MCPClient",
    "build_server",
    "error",
    "parse_result",
    "safe_tool",
    "stdio_params",
]
