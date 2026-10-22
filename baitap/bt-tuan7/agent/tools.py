"""Tool registry: khai báo tool bằng decorator, tự sinh JSON schema từ type hints."""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Any, Callable, get_type_hints

_PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., Any]

    def schema(self) -> dict[str, Any]:
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


def _infer_parameters(fn: Callable[..., Any]) -> dict[str, Any]:
    hints = get_type_hints(fn)
    props, required = {}, []
    for name, p in inspect.signature(fn).parameters.items():
        props[name] = {"type": _PY_TO_JSON.get(hints.get(name, str), "string")}
        if p.default is inspect.Parameter.empty:
            required.append(name)
    return {"type": "object", "properties": props, "required": required}


def _drop_unknown(fn: Callable[..., Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """Một số model gửi thừa tham số (vd 'reason'); bỏ đi thay vì làm tool lỗi."""
    params = inspect.signature(fn).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return arguments
    return {k: v for k, v in arguments.items() if k in params}


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> Tool:
        self._tools[tool.name] = tool
        return tool

    def tool(self, name: str | None = None, description: str | None = None,
             parameters: dict[str, Any] | None = None) -> Callable:
        """@registry.tool() — mô tả lấy từ docstring, schema suy từ chữ ký hàm."""
        def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.register(Tool(
                name=name or fn.__name__,
                description=description or inspect.getdoc(fn) or "",
                parameters=parameters or _infer_parameters(fn),
                fn=fn,
            ))
            return fn
        return deco

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    def names(self) -> list[str]:
        return list(self._tools)

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        """Chạy tool; lỗi được trả thành text để model tự sửa thay vì làm sập loop."""
        tool = self._tools.get(name)
        if tool is None:
            return f"ERROR: tool '{name}' không tồn tại. Tool hợp lệ: {', '.join(self._tools)}"
        arguments = _drop_unknown(tool.fn, arguments)
        try:
            result = tool.fn(**arguments)
        except Exception as e:  # noqa: BLE001
            return f"ERROR: {type(e).__name__}: {e}"
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
