"""Plugin cho B2. Có 2 chế độ để so sánh token:

    CodeModePlugin(log_dir)       -> tool run_code(code): raw log ở lại trong sandbox
    NativeLogToolsPlugin(log_dir) -> tool list_logs/read_log: raw log đi vào context (baseline)
"""
from __future__ import annotations

from pathlib import Path

from agent.tools import ToolRegistry

from .sandbox import SandboxConfig

RUN_CODE_DESCRIPTION = """Chạy chương trình Python trong sandbox (không mạng, chỉ đọc /data chứa log).
Dùng `import tools`: tools.list_files(pattern), tools.read_file(path), tools.grep(pattern, path_glob).
Xử lý/tổng hợp dữ liệu trong code và CHỈ print kết quả cuối ngắn gọn (không print raw log)."""


class CodeModePlugin:
    def __init__(self, log_dir: str | Path, config: SandboxConfig | None = None):
        self.log_dir = Path(log_dir)
        self.config = config or SandboxConfig()

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký run_code(code) với RUN_CODE_DESCRIPTION; mount log_dir -> /data.
        Trả stdout (kèm stderr/exit_code nếu lỗi, ghi chú nếu timed_out/truncated)."""
        raise NotImplementedError


class NativeLogToolsPlugin:
    def __init__(self, log_dir: str | Path):
        self.log_dir = Path(log_dir)

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký list_logs() và read_log(path) trả TOÀN BỘ nội dung (baseline để so sánh)."""
        raise NotImplementedError
