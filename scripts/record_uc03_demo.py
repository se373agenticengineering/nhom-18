"""Record the fictional UC-03 web smoke demo in an isolated local runtime.

Requires: pip install playwright, and Edge (--channel msedge) or Playwright Chromium.
The video is a local smoke recording, without narration or restart/idempotency demo.
It is not a substitute for the final assessed presentation.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def record(output: Path, channel: str | None = "msedge") -> dict:
    import uvicorn
    from playwright.sync_api import expect, sync_playwright

    from opsagent.api.app import create_app

    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="uc03-video-") as runtime:
        with socket.socket() as allocation:
            allocation.bind(("127.0.0.1", 0))
            port = allocation.getsockname()[1]
        app = create_app(Path(runtime), ROOT / "data/hr")
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=1):
                        break
                except (OSError, URLError):
                    if time.monotonic() > deadline:
                        raise RuntimeError("Local demo server did not become ready") from None
                    time.sleep(0.1)
            browser_errors = []
            steps = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, channel=channel or None)
                context = browser.new_context(
                    viewport={"width": 1440, "height": 1080},
                    record_video_dir=str(output),
                    record_video_size={"width": 1440, "height": 1080},
                )
                page = context.new_page()
                page.on("pageerror", lambda error: browser_errors.append(str(error)))
                page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
                video = page.video

                def capture(name):
                    if name != "04-hr-attendance":
                        page.locator("#leave-result").evaluate("element => element.scrollTop = element.scrollHeight")
                    page.screenshot(path=str(output / (name + ".png")), full_page=False)
                    steps.append(name)
                    page.wait_for_timeout(1800)  # Deliberate reading time in the exported video.

                def login(code):
                    page.locator("#code").select_option(code)
                    page.locator("#login-form button").click()
                    expect(page.locator("#workspace")).to_be_visible()

                def logout():
                    page.locator("#logout").click()
                    expect(page.locator("#login-panel")).to_be_visible()
                    page.evaluate("window.scrollTo(0, 0)")

                login("nhanvien-012")
                page.locator("#message").fill("Cho em nghỉ phép năm ngày 02/11/2026.")
                page.locator("#request-approval").check()
                page.locator("#leave-form button").click()
                expect(page.locator("#leave-result")).to_contain_text('"status": "waiting_approval"')
                first = json.loads(page.locator("#leave-result").inner_text())
                page.locator("#leave-result").scroll_into_view_if_needed()
                capture("01-employee-waiting")
                page.locator("#message").fill("Cho em nghỉ phép năm ngày 03/11/2026.")
                page.locator("#leave-form button").click()
                expect(page.locator("#leave-result")).not_to_contain_text(first["run_id"])
                expect(page.locator("#leave-result")).to_contain_text('"status": "waiting_approval"')
                second = json.loads(page.locator("#leave-result").inner_text())
                logout()
                login("quanly-q1")
                page.locator("#refresh").click()
                expect(page.locator(".approval")).to_have_count(2)
                row = page.locator(".approval").filter(has_text=first["approval_id"])
                row.get_by_role("button", name="Duyệt", exact=True).click()
                expect(page.locator("#leave-result")).to_contain_text('"applied": true')
                page.locator("#leave-result").scroll_into_view_if_needed()
                capture("02-manager-approved")
                row = page.locator(".approval").filter(has_text=second["approval_id"])
                row.get_by_role("button", name="Từ chối", exact=True).click()
                expect(page.locator("#leave-result")).to_contain_text('"approval_status": "rejected"')
                page.locator("#leave-result").scroll_into_view_if_needed()
                capture("03-manager-rejected")
                logout()
                login("nhansu")
                page.locator("#attendance-form button").click()
                expect(page.locator("#attendance-table tbody tr")).to_have_count(12)
                page.locator("#attendance-table").scroll_into_view_if_needed()
                capture("04-hr-attendance")
                with app.state.workflow.repository.connect() as db:
                    writes = db.execute("SELECT count(*) FROM leave_updates").fetchone()[0]
                assert writes == 1, writes
                assert not browser_errors, browser_errors
                context.close()  # Finalizes the WebM before renaming it.
                video.save_as(str(output / "uc03-web-smoke.webm"))
                video.delete()
                browser.close()
            manifest = {
                "recorded_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(),
                "mode": "offline_rule_engine_demo",
                "video": "uc03-web-smoke.webm",
                "browser_channel": channel or "chromium",
                "screenshots": steps,
                "approval_count": 2,
                "hr_write_count": writes,
                "attendance_alerts": 12,
                "browser_errors": browser_errors,
                "scope": "Employee waiting, manager approve/reject, HR attendance. No narration or restart demo.",
            }
            (output / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            return manifest
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New local artifact directory; do not commit recordings"
    )
    parser.add_argument("--channel", default="msedge", help="msedge, chrome, or empty string for installed Chromium")
    args = parser.parse_args()
    print(json.dumps(record(args.output.resolve(), args.channel), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
