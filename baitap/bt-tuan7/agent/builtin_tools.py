"""Vài tool mẫu để chạy thử loop. Tool của từng challenge nằm trong module riêng."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .tools import ToolRegistry


def register_builtin_tools(registry: ToolRegistry, workdir: str | Path = ".") -> None:
    root = Path(workdir).resolve()

    @registry.tool()
    def get_time() -> str:
        """Trả về thời gian hiện tại (ISO 8601)."""
        return datetime.now().isoformat(timespec="seconds")

    @registry.tool()
    def calculator(expression: str) -> str:
        """Tính biểu thức số học, vd '2*(3+4)'."""
        if not set(expression) <= set("0123456789+-*/(). %"):
            return "ERROR: chỉ cho phép số và + - * / ( ) . %"
        return str(eval(expression, {"__builtins__": {}}, {}))  # noqa: S307 — đã lọc ký tự

    @registry.tool()
    def read_file(path: str, max_lines: int = 200) -> str:
        """Đọc file văn bản trong thư mục làm việc (tối đa max_lines dòng)."""
        p = (root / path).resolve()
        if root not in p.parents and p != root:
            return "ERROR: không được đọc ngoài thư mục làm việc"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        more = f"\n... ({len(lines) - max_lines} dòng nữa)" if len(lines) > max_lines else ""
        return "\n".join(lines[:max_lines]) + more
