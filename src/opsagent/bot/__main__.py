"""Chạy Telegram bot bằng `python -m opsagent.bot` (dùng `.env` hoặc biến môi trường)."""

from __future__ import annotations

import argparse
import os
import threading
import time
from urllib.parse import urlparse

from dotenv import load_dotenv

from opsagent.bot.app import run_polling


def _start_demo_api(api_url: str, *, with_hr: bool = False) -> None:
    import uvicorn

    from opsagent.api.demo_agent import create_demo_backend_app

    parsed = urlparse(api_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8000
    app = create_demo_backend_app(
        gateway_secret=os.getenv("OPSAGENT_GATEWAY_SECRET") or None,
        with_hr=with_hr,
    )
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="demo-api")
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Chạy Telegram adapter bot cho Business Ops Agent")
    parser.add_argument(
        "--with-demo-api",
        action="store_true",
        help="Khởi chạy kèm API backend demo nội bộ tại OPSAGENT_API_URL (mặc định bot chỉ gọi API ngoài).",
    )
    parser.add_argument(
        "--with-hr",
        action="store_true",
        help="Kích hoạt thêm HRWorkflow khi chạy cùng --with-demo-api.",
    )
    args = parser.parse_args(argv)
    load_dotenv()
    if args.with_demo_api:
        _start_demo_api(os.getenv("OPSAGENT_API_URL", "http://127.0.0.1:8000"), with_hr=args.with_hr)
    run_polling()


if __name__ == "__main__":
    main()
