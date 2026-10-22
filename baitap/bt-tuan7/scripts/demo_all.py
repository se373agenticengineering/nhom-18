"""Run available integration demos; never treat missing plugins as measured results."""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DEMOS = ("demo_memory.py", "demo_compact.py", "bench_codemode.py")


def redact(text: str) -> str:
    """Remove configured secrets and common credential representations before writing."""
    secrets = [value for key, value in os.environ.items()
               if any(part in key.upper() for part in ("API_KEY", "TOKEN", "SECRET", "PASSWORD")) and value]
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)(bearer\s+)\S+", r"\1[REDACTED]", text)
    return re.sub(r'''(?i)((?:api[_-]?key|authorization|password|secret)\s*[=:]\s*["']?)[^\s,"'}]+''',
                  r"\1[REDACTED]", text)


def pending_reason(path: Path) -> str | None:
    if not path.is_file():
        return "Script chưa được bàn giao."
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main":
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                body = body[1:]
            if len(body) == 1 and isinstance(body[0], ast.Raise):
                error = body[0].exc
                if isinstance(error, ast.Call):
                    error = error.func
                if isinstance(error, ast.Name) and error.id == "NotImplementedError":
                    return "main() vẫn là stub NotImplementedError."
    return None


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "reports/demo_output")
    parser.add_argument("--timeout", type=float, default=600, help="Giây tối đa mỗi demo")
    parser.add_argument("--only", choices=["memory", "compact", "codemode"], help="Chỉ ghép một challenge đã được bàn giao")
    parser.add_argument("--web-url", help="Với --only memory: demo A qua Web API bằng demo_web_memory.py")
    parser.add_argument("--model", help="Model cho demo A (Web hoặc trực tiếp)")
    parser.add_argument("--tool-mode", choices=["native", "prompt"], help="Tool mode cho demo A")
    parser.add_argument("--memory-db", type=Path, help="Database riêng cho demo_memory.py")
    parser.add_argument("--reset-memory", action="store_true", help="Xóa database demo được chọn trước khi chạy A trực tiếp")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout phải lớn hơn 0")
    if args.web_url and args.only != "memory":
        parser.error("--web-url cần --only memory")
    if args.web_url and (args.memory_db or args.reset_memory):
        parser.error("--memory-db/--reset-memory chỉ dùng cho demo A trực tiếp")
    sys.path.insert(0, str(ROOT))
    from agent.config import load_dotenv
    load_dotenv(ROOT / ".env")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    results = []
    selected = {"memory": "demo_memory.py", "compact": "demo_compact.py", "codemode": "bench_codemode.py"}
    if args.web_url:
        selected["memory"] = "demo_web_memory.py"
    for name in ([selected[args.only]] if args.only else DEMOS):
        item = {"script": name, "status": "skipped", "returncode": None}
        stdout = stderr = ""
        try:
            reason = pending_reason(ROOT / "scripts" / name)
            if reason:
                item["reason"] = reason
            else:
                command = [sys.executable, str(ROOT / "scripts" / name)]
                if name == "demo_web_memory.py":
                    command += ["--url", args.web_url, "--out", str(out / "memory-web")]
                    if args.model:
                        command += ["--model", args.model]
                    if args.tool_mode:
                        command += ["--tool-mode", args.tool_mode]
                elif name == "demo_memory.py":
                    command += ["--out", str(out / "memory-direct")]
                    if args.memory_db:
                        command += ["--db", str(args.memory_db.resolve())]
                    if args.reset_memory:
                        command.append("--reset")
                    if args.model:
                        command += ["--model", args.model]
                    if args.tool_mode:
                        command += ["--tool-mode", args.tool_mode]
                process = subprocess.run(command,
                                         cwd=ROOT, env=env, capture_output=True,
                                         encoding="utf-8", errors="replace", timeout=args.timeout)
                stdout, stderr = process.stdout, process.stderr
                item.update(status="passed" if process.returncode == 0 else "failed",
                            returncode=process.returncode)
        except subprocess.TimeoutExpired as exc:
            item.update(status="timeout", reason=f"Quá {args.timeout:g} giây.")
            stdout = exc.stdout or b""
            stderr = exc.stderr or b""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
        except (OSError, SyntaxError) as exc:
            item.update(status="failed", reason=redact(str(exc)))
        log_name = Path(name).stem + ".log"
        (out / log_name).write_text(redact(
            f"status: {item['status']}\nreason: {item.get('reason', '')}\n"
            f"returncode: {item['returncode']}\n\nSTDOUT\n{stdout}\nSTDERR\n{stderr}"), encoding="utf-8")
        item["log"] = log_name
        results.append(item)
        print(f"{name}: {item['status']}")
    exit_code = (1 if any(r["status"] in ("failed", "timeout") for r in results)
                 else 2 if any(r["status"] == "skipped" for r in results) else 0)
    summary = {"created_at": datetime.now(timezone.utc).isoformat(),
               "exit_code": exit_code, "results": results,
               "note": "passed chỉ xác nhận exit code 0 của script, chưa xác nhận chất lượng đáp án."}
    (out / "summary.json").write_text(redact(json.dumps(summary, ensure_ascii=False, indent=2)), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
