"""Client MCP đồng bộ, giữ một session mở suốt vòng đời (không mở lại mỗi lời gọi).

Session chạy trong một event loop riêng ở thread nền; `call()` chặn tới khi có kết quả,
nên harness và LangGraph (đồng bộ) gọi được như hàm thường.

Mỗi lời gọi đi qua `on_call(record)` với tên tool, tham số, kết quả và thời gian, để
adapter ghi trace `kind="mcp"` (contracts §7).
"""

from __future__ import annotations

import asyncio
import atexit
import json
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver import MCPServer

from .server import error

_OPEN: weakref.WeakSet[MCPClient] = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    for client in list(_OPEN):
        client.close()


def stdio_params(module: str, *args: str, env: dict[str, str] | None = None) -> StdioServerParameters:
    """Tham số chạy server `python -m <module> <args>` qua stdio bằng đúng interpreter hiện tại."""
    return StdioServerParameters(command=sys.executable, args=["-m", module, *args], env=env)


def parse_result(result: Any) -> dict:
    """Đổi `CallToolResult` thành dict; lỗi giao thức (sai schema…) thành `validation_failed`."""
    text = "".join(getattr(block, "text", "") for block in result.content or [])
    if result.is_error:
        return error("validation_failed", "Invalid tool arguments")
    if isinstance(result.structured_content, dict):
        data = result.structured_content
        return data.get("result", data) if set(data) == {"result"} else data
    try:
        data = json.loads(text)
    except ValueError:
        return error("internal", "Tool returned a non-JSON result")
    return data if isinstance(data, dict) else error("internal", "Tool returned a non-object result")


class MCPClient:
    """Kết nối tới một MCP server (stdio hoặc in-process) và gọi tool đồng bộ.

    - `timeout`: giây cho mỗi lần gọi; quá hạn trả `tool_timeout` (retryable).
    - `max_retries`: số lần thử lại khi lỗi `retryable`, tối đa 2 (contracts §6).
    - `no_retry`: tool có side effect, không bao giờ thử lại.
    """

    def __init__(
        self,
        name: str,
        target: MCPServer | StdioServerParameters,
        *,
        timeout: float = 10.0,
        max_retries: int = 0,
        no_retry: Iterable[str] = (),
        on_call: Callable[[dict], None] | None = None,
        connect_timeout: float = 30.0,
    ):
        if timeout <= 0 or not 0 <= max_retries <= 2:
            raise ValueError("Invalid timeout/retry policy")
        self.name = name
        self.target = target
        self.timeout = timeout
        self.max_retries = max_retries
        self.no_retry = frozenset(no_retry)
        self.on_call = on_call
        self._client: Client | None = None
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        self._failure: BaseException | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name=f"mcp-{name}", daemon=True)
        self._thread.start()
        if not self._ready.wait(connect_timeout) or self._failure is not None:
            self.close()
            raise ConnectionError(f"Cannot connect to MCP server {name}") from self._failure
        _OPEN.add(self)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        finally:
            self._loop.close()

    async def _serve(self) -> None:
        # Vào và ra khỏi `Client` trong cùng một task, đúng yêu cầu cancel scope của anyio.
        self._stop = asyncio.Event()
        try:
            async with Client(self.target) as client:
                self._client = client
                self._ready.set()
                await self._stop.wait()
        except BaseException as exc:  # noqa: BLE001 - báo lại cho thread gọi
            self._failure = exc
        finally:
            self._client = None
            self._ready.set()

    def list_tools(self) -> list[str]:
        result = self._submit(self._client.list_tools(), self.timeout)
        return [tool.name for tool in result.tools]

    def _submit(self, coro, timeout: float):
        if self._client is None:
            coro.close()
            raise ConnectionError(f"MCP server {self.name} is not connected")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _once(self, tool: str, arguments: dict) -> dict:
        try:
            result = self._submit(
                self._client.call_tool(tool, arguments, read_timeout_seconds=self.timeout), self.timeout
            )
        except TimeoutError:
            return error("tool_timeout", "MCP tool timed out", True)
        except ConnectionError:
            return error("tool_error", "MCP server is not connected", True)
        except Exception:  # noqa: BLE001 - lỗi transport, trả lỗi an toàn
            return error("tool_error", "MCP call failed; no data was inferred", True)
        return parse_result(result)

    def call(self, tool: str, arguments: dict, context: dict | None = None) -> dict:
        """Gọi `tool` với `arguments` (đã gồm `identity`); `context` chỉ đi vào record trace."""
        attempts = 1 if tool in self.no_retry else self.max_retries + 1
        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            result = self._once(tool, arguments)
            if self.on_call:
                self.on_call(
                    {
                        "server": self.name,
                        "tool": tool,
                        "arguments": arguments,
                        "result": result,
                        "attempt": attempt,
                        "duration_ms": round((time.perf_counter() - started) * 1000),
                        **(context or {}),
                    }
                )
            if not result.get("error", {}).get("retryable"):
                break
        return result

    def close(self) -> None:
        _OPEN.discard(self)
        if self._stop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)

    def __enter__(self) -> MCPClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
