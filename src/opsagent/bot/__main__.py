"""Chạy Telegram bot bằng `python -m opsagent.bot` (dùng `.env` hoặc biến môi trường)."""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv

from opsagent.assistant.llm_startup import PROBE_DEADLINE_SECONDS
from opsagent.bot.app import run_polling

log = logging.getLogger("opsagent.bot")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _start_demo_api(
    api_url: str,
    *,
    internal_secret: str | None = None,
    with_hr: bool = False,
    startup_timeout: float = PROBE_DEADLINE_SECONDS + 15.0,
) -> tuple[Any, threading.Thread, str]:
    import uvicorn

    from opsagent.api.demo_agent import create_demo_backend_app

    parsed = urlparse(api_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8000
    secret = (internal_secret if internal_secret is not None else os.getenv("OPSAGENT_GATEWAY_SECRET") or "").strip()
    if not secret:
        if host not in _LOOPBACK_HOSTS:
            raise RuntimeError("Thiếu OPSAGENT_GATEWAY_SECRET khi khởi chạy demo API ngoài loopback (fail-closed).")
        secret = secrets.token_urlsafe(32)
        log.warning("Chưa đặt OPSAGENT_GATEWAY_SECRET; tự sinh secret ngẫu nhiên cho demo API cục bộ.")
    app = create_demo_backend_app(
        internal_secret=secret,
        with_hr=with_hr,
    )
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="demo-api")
    thread.start()
    # Lifespan còn gọi thử LLM (tối đa `PROBE_DEADLINE_SECONDS`): chờ tới khi API sẵn sàng hẳn hoặc thất bại,
    # không để bot polling trong lúc backend vẫn có thể tắt vì lỗi cấu hình.
    deadline = time.monotonic() + startup_timeout
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        raise RuntimeError(
            "Demo API không khởi động được (thường do cấu hình LLM: thiếu biến hoặc key bị từ chối). Xem log phía trên."
        )
    return server, thread, secret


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
        api_url = os.getenv("OPSAGENT_API_URL", "http://127.0.0.1:8000")
        _, _, secret = _start_demo_api(
            api_url,
            internal_secret=os.getenv("OPSAGENT_GATEWAY_SECRET") or None,
            with_hr=args.with_hr,
        )
        run_polling(api_url=api_url, gateway_secret=secret)
        return
    run_polling()


if __name__ == "__main__":
    main()
