"""Plugin cho B2. Có 2 chế độ để so sánh token:

    CodeModePlugin(log_dir)       -> tool run_code(code): raw log ở lại trong sandbox
    NativeLogToolsPlugin(log_dir) -> tool list_logs/read_log: raw log đi vào context (baseline)
"""
from __future__ import annotations

import re
from pathlib import Path

from agent.tools import ToolRegistry

from .sandbox import SandboxConfig, docker_available, ensure_image, run_python

RUN_CODE_DESCRIPTION = """Chạy chương trình Python trong sandbox (không mạng, chỉ đọc /data chứa log).
Dùng `import tools`: tools.list_files(pattern), tools.read_file(path), tools.grep(pattern, path_glob).
Xử lý/tổng hợp dữ liệu trong code và CHỈ print kết quả cuối ngắn gọn (không print raw log).

API (đường dẫn tương đối dưới /data):
- tools.list_files(pattern="**/*") -> list[str]   vd tools.list_files("**/*.log")
- tools.read_file(path) -> str                    toàn bộ nội dung một file
- tools.grep(pattern, path_glob="**/*.log", max_hits=1000) -> list[{"file","line_no","line"}]   pattern là regex

Dữ liệu: /data/<service>/<YYYY-MM-DD>.log, service gồm gateway, auth, orders, payments, inventory. Mỗi dòng:
  2026-10-20T09:15:02.123Z LEVEL service request_id=req-xxxxxxxx code=E1234 msg="..." latency_ms=123
LEVEL là INFO|WARN|ERROR; dòng INFO có code=-. Chỉ stdout được trả về (tối đa vài nghìn ký tự), nên hãy tổng hợp
bằng collections.Counter/regex rồi print kết quả. Biến không giữ lại giữa các lần gọi."""

_FENCE = re.compile(r"^\s*```(?:python|py)?\s*\n(.*?)\n?```\s*$", re.DOTALL)


def _strip_fences(code: str) -> str:
    """Model hay bọc code trong ```python ...```; bỏ rào để khỏi SyntaxError vô nghĩa."""
    m = _FENCE.match(code)
    return m.group(1) if m else code


class CodeModePlugin:
    def __init__(self, log_dir: str | Path, config: SandboxConfig | None = None):
        self.log_dir = Path(log_dir)
        self.config = config or SandboxConfig()

    def _config(self) -> SandboxConfig:
        mounts = {**self.config.mounts, str(self.log_dir.resolve()): "/data"}
        return SandboxConfig(self.config.image, self.config.timeout_s, self.config.memory, self.config.cpus,
                             self.config.pids_limit, self.config.max_output_chars, mounts)

    def run(self, code: str) -> str:
        """Chạy code trong sandbox và định dạng kết quả để đưa lại cho model."""
        if not docker_available():
            return ("ERROR: Docker không sẵn sàng (daemon chưa chạy hoặc chưa cài Docker Desktop). "
                    "Không thể chạy run_code; hãy trả lời dựa trên thông tin đã có hoặc báo người dùng bật Docker.")
        if not self.log_dir.is_dir():
            return f"ERROR: thư mục log '{self.log_dir}' không tồn tại (chạy scripts/gen_logs.py trước)."
        cfg = self._config()
        try:
            ensure_image(cfg.image)
            res = run_python(_strip_fences(code), cfg)
        except RuntimeError as e:
            return f"ERROR: sandbox lỗi: {e}"
        notes = []
        if res.timed_out:
            notes.append(f"[timeout: bị dừng sau {cfg.timeout_s}s; hãy tối ưu code hoặc thu hẹp phạm vi]")
        if res.truncated:
            notes.append(f"[output bị cắt ở {cfg.max_output_chars} ký tự; hãy print kết quả ngắn gọn hơn]")
        if res.exit_code != 0 and not res.timed_out:
            tail = f"\n--- stderr ---\n{res.stderr}" if res.stderr else ""
            oom = " (có thể hết bộ nhớ)" if res.exit_code == 137 else ""
            notes.insert(0, f"[exit_code={res.exit_code}{oom}]{tail}")
        if not res.stdout and not notes:
            return "(chương trình chạy xong nhưng không in gì; hãy print kết quả cuối)"
        return "\n".join(p for p in [res.stdout, *notes] if p)

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký run_code(code) với RUN_CODE_DESCRIPTION; mount log_dir -> /data.
        Trả stdout (kèm stderr/exit_code nếu lỗi, ghi chú nếu timed_out/truncated)."""
        @registry.tool(name="run_code", description=RUN_CODE_DESCRIPTION)
        def run_code(code: str) -> str:
            return self.run(code)


class NativeLogToolsPlugin:
    def __init__(self, log_dir: str | Path):
        self.log_dir = Path(log_dir)

    def _safe(self, path: str) -> Path:
        root = self.log_dir.resolve()
        p = Path(path)
        if ".." in p.parts:
            raise PermissionError(f"đường dẫn không hợp lệ (có '..'): {path}")
        full = (p if p.is_absolute() else root / p).resolve()
        if root not in full.parents:
            raise PermissionError(f"chỉ được đọc dưới thư mục log: {path}")
        return full

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký list_logs() và read_log(path) trả TOÀN BỘ nội dung (baseline để so sánh)."""
        @registry.tool(name="list_logs", description="Liệt kê các file log (đường dẫn tương đối, mỗi dòng một file).")
        def list_logs() -> str:
            root = self.log_dir.resolve()
            if not root.is_dir():
                return f"ERROR: thư mục log '{self.log_dir}' không tồn tại."
            return "\n".join(f.relative_to(root).as_posix() for f in sorted(root.glob("*/*.log")))

        @registry.tool(name="read_log", description="Đọc TOÀN BỘ nội dung một file log theo đường dẫn từ list_logs.")
        def read_log(path: str) -> str:
            try:
                f = self._safe(path)
                if not f.is_file():
                    return f"ERROR: không có file '{path}'. Dùng list_logs để xem danh sách."
                return f.read_text(encoding="utf-8", errors="replace")
            except (PermissionError, OSError) as e:
                return f"ERROR: {e}"
