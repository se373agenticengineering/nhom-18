"""Opt-in real Gemini/Docker/UI acceptance. Never collected by pytest.

Run from bt-tuan7: python web/tests/live_acceptance.py --out reports/demo_output/ui-live
Requires Playwright + Chrome, the project .env, and the sandbox Docker image.
The server and generated data use a temporary directory; existing memory is kept.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from agent.config import AgentConfig  # noqa: E402
from scripts.demo_web_memory import evaluate  # noqa: E402
from scripts.gen_logs import generate  # noqa: E402


def run(out: Path, port: int, resume: bool = False) -> int:
    from playwright.sync_api import sync_playwright

    cfg = AgentConfig.from_env(ROOT / ".env")
    out.mkdir(parents=True, exist_ok=True)
    summary = {"model": cfg.model, "tool_mode": "prompt", "kind": "real-model-live-ui",
               "checks": {}, "measurements": {}, "records": [], "status": "running"}
    if resume and (out / "summary.json").exists():
        previous = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        (out / "previous-attempt.json").write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding="utf-8")
        if previous.get("model") == cfg.model:
            summary["checks"] = {k: v for k, v in previous.get("checks", {}).items() if v is True}
            summary["records"] = previous.get("records", [])

    def save(name, value):
        text = json.dumps(value, ensure_ascii=False, indent=2)
        if cfg.api_key:
            text = text.replace(cfg.api_key, "[REDACTED]")
        (out / name).write_text(text, encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="bt7-live-ui-") as temp:
        work = Path(temp)
        truth = generate(work / "data/logs", lines=1500, seed=42, test_log=True)
        save("log-answers.json", truth)
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8",
                   LLM_STREAM="false", AGENT_LOG_DIR="", LLM_MAX_RETRIES="1")
        with tempfile.TemporaryFile(mode="w+b") as server_log:
            server = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "web.app:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=work, env=env, stdout=server_log, stderr=server_log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                url = f"http://127.0.0.1:{port}"
                for _ in range(60):
                    try:
                        urllib.request.urlopen(url, timeout=1).close()
                        break
                    except OSError:
                        time.sleep(.25)
                else:
                    raise RuntimeError("Uvicorn did not start")
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="chrome", headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1100}, device_scale_factor=1)
                    page.set_default_timeout(30000)
                    page.goto(url)
                    page.locator('[name="tool_mode"]').select_option("prompt")
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))

                    def idle():
                        page.wait_for_function("!state.busy", timeout=600000)
                        error = page.locator("#notice").inner_text()
                        if error:
                            raise RuntimeError(error)

                    def create(features=None, limit=32000):
                        for feature in ("memory", "compaction", "codemode", "native_log_tools"):
                            page.locator(f'[name="{feature}"]').set_checked(bool((features or {}).get(feature)))
                        page.locator('[name="context_limit"]').fill(str(limit))
                        page.locator("#create").click()
                        idle()
                        page.evaluate("() => { window.liveEvents = []; window.originalEventReceived ||= eventReceived; eventReceived = e => { liveEvents.push(e); originalEventReceived(e); }; }")

                    def chat(prompt):
                        page.evaluate("liveEvents = []")
                        page.locator("#message").fill(prompt)
                        page.locator("#send").click()
                        idle()
                        events = page.evaluate("liveEvents")
                        if not events or events[-1]["type"] != "final":
                            raise RuntimeError("Chat did not reach final")
                        return events

                    def record(name, events):
                        data = page.evaluate("async () => ({session_id: state.id, state: await (await request(`/api/sessions/${state.id}/state`)).json(), points: [...state.points]})")
                        data["events"] = events
                        save(name + ".json", data)
                        summary["records"].append(name)
                        save("summary.json", summary)
                        return data

                    def shot(name, tab):
                        page.locator(f"#tab-{tab}").click()
                        page.locator(f"#{tab}").evaluate("el => el.scrollTop = 0")
                        page.screenshot(path=str(out / (name + ".png")), full_page=True)

                    def end():
                        page.locator("#end").click()
                        idle()

                    if not (resume and summary["checks"].get("core_tool_stream") and summary["checks"].get("memory_five_checks")):
                        create()
                        events = chat("Hãy gọi calculator để tính 17*23, rồi trả lời kết quả. Bắt buộc dùng tool calculator.")
                        summary["checks"]["core_tool_stream"] = any(e["type"] == "tool_result" and e["data"]["name"] == "calculator" and "391" in str(e["data"]["result"]) for e in events)
                        record("core", events)
                        shot("core", "tools")
                        end()
                        print("Core real-model UI finished", flush=True)

                        page.reload()
                        page.locator('[name="tool_mode"]').select_option("prompt")
                        page.evaluate((ROOT / "web/tests/memory-live.js").read_text(encoding="utf-8"))
                        for index in range(5):
                            page.evaluate("i => { window.stepResult = null; window.stepError = null; demoMemoryStep(i).then(r => window.stepResult = r).catch(e => window.stepError = e.message); }", index)
                            page.wait_for_function("window.stepResult !== null || window.stepError !== null", timeout=600000)
                            error = page.evaluate("window.stepError")
                            records = page.evaluate("window.demoRecords")
                            save("memory-records.json", records)
                            if error:
                                raise RuntimeError("Memory step " + str(index + 1) + ": " + error)
                            shot("memory-step-" + str(index + 1), "tools" if index == 0 else "memory")
                            print("Memory real UI step", index + 1, "finished", flush=True)
                        result = evaluate(records)
                        save("memory-summary.json", result)
                        summary["checks"]["memory_five_checks"] = result["status"] == "passed"

                    create({"compaction": True}, limit=8000)
                    b1_events = []
                    for turn in range(3):
                        prompt = ("Đang điều tra refresh token race condition. Giữ API backward compatible. "
                                  "Đã thử tăng TTL và retry nhưng chưa sửa được. Bước tiếp theo là serialize refresh bằng lock. "
                                  f"Lượt {turn + 1}: gọi read_file(path=\"data/auth.test.log\", max_lines=150) để đọc log, "
                                  "sau đó ghi nhận ngắn gọn kết quả; không gọi checkpoint.")
                        events = chat(prompt)
                        b1_events.extend(events)
                        record(f"b1-turn-{turn + 1}", events)
                        print("B1 log turn", turn + 1, "finished", flush=True)
                    shot("b1-before-compact", "context")
                    page.evaluate("liveEvents = []")
                    page.locator("#compact").click()
                    idle()
                    compact_events = page.evaluate("liveEvents")
                    b1_events.extend(compact_events)
                    record("b1-compact", compact_events)
                    shot("b1-after-compact", "context")
                    events = chat("Đang điều tra lỗi gì, hai cách nào đã thử không thành công và bước tiếp theo là gì? Không đọc lại file/log; trả lời từ checkpoint.")
                    b1_events.extend(events)
                    record("b1-recall", events)
                    shot("b1-recall", "context")
                    compactions = [e["data"] for e in b1_events if e["type"] == "compacted"]
                    answer = events[-1]["data"]["content"].lower()
                    summary["checks"]["b1_compacted_and_reduced"] = any(c["tokens_after"] < c["tokens_before"] for c in compactions)
                    summary["checks"]["b1_recall_without_log"] = not any(e["type"] == "tool_call" for e in events) and "ttl" in answer and "retry" in answer and any(s in answer for s in ("lock", "serial", "khóa"))
                    save("b1-compactions.json", compactions)
                    end()

                    from scripts.bench_codemode import grade, security_demo
                    for mode in ("codemode", "native_log_tools"):
                        create({mode: True}, limit=32000)
                        events = chat("Service nào có nhiều dòng ERROR nhất? Bao nhiêu dòng? Hãy đọc tất cả log qua tool, không đoán. Chỉ trả lời service và số dòng ERROR.")
                        data = record("b2-" + mode, events)
                        correct = grade("top_error_service", events[-1]["data"]["content"], truth["top_error_service"])
                        summary["measurements"][mode] = {"correct": correct, "usage_total": data["state"]["usage_total"]}
                        # A baseline's wrong answer is an experimental result,
                        # not a failure to demonstrate its tool/UI integration.
                        if mode == "codemode":
                            summary["checks"]["b2_codemode_correct"] = correct
                        required = "run_code" if mode == "codemode" else "read_log"
                        summary["checks"]["b2_" + mode + "_tool"] = any(e["type"] == "tool_call" and e["data"]["name"] == required for e in events)
                        page.locator("#tab-tools").click()
                        page.locator("#tool-list details").evaluate_all("els => els.forEach(el => el.open = true)")
                        shot("b2-" + mode, "tools")
                        end()
                        print("B2", mode, "real UI finished; usage", data["state"]["usage_total"], flush=True)
                    security = security_demo(work / "data/logs")
                    save("sandbox-security.json", security)
                    expected = ("Network is unreachable", "Read-only file system", "PermissionError",
                                "PermissionError", "[timeout:", "exit_code=137")
                    summary["checks"]["sandbox_security"] = len(security) == len(expected) and all(
                        marker in result[1] for marker, result in zip(expected, security))
                    summary["checks"]["no_page_errors"] = not errors
                    summary["page_errors"] = errors
                    browser.close()
            except Exception as exc:
                summary["error"] = str(exc).replace(cfg.api_key, "[REDACTED]")
                print("Live acceptance stopped:", type(exc).__name__, summary["error"][:500], flush=True)
            finally:
                server.terminate()
                server.wait(timeout=15)
                server_log.seek(0)
                logs = server_log.read().decode("utf-8", errors="replace")
                summary["checks"]["key_absent_server_log"] = cfg.api_key not in logs
                (out / "server.log").write_text(logs.replace(cfg.api_key, "[REDACTED]"), encoding="utf-8")
    summary["records"] = list(dict.fromkeys(summary["records"]))
    summary["status"] = "passed" if not summary.get("error") and all(summary["checks"].values()) else "failed"
    save("summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0 if summary["status"] == "passed" else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "reports/demo_output/ui-live")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--resume", action="store_true", help="Keep successful core/memory evidence from the same model")
    args = parser.parse_args()
    raise SystemExit(run(args.out.resolve(), args.port, args.resume))
