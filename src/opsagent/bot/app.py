"""Khởi tạo `python-telegram-bot` v21+ Application (long polling) và CLI chạy bot (#64)."""

from __future__ import annotations

import os
from typing import Any

from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from opsagent.bot.client import InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import (
    CALLBACK_PREFIX,
    ChatMessenger,
    configure_default_messenger,
    httpx_telegram_transport,
)
from opsagent.gateway.telegram import TelegramGateway


def build_telegram_app(
    token: str,
    *,
    gateway: TelegramGateway | None = None,
    api: InternalApiClient | None = None,
    api_url: str | None = None,
    gateway_secret: str | None = None,
    notifier: ChatMessenger | None = None,
) -> tuple[Application, TelegramBotHandlers]:
    """Dựng `Application` với long polling, concurrent_updates và các handler adapter Telegram."""
    gw = gateway or TelegramGateway()
    if api is not None:
        api_client = api
    else:
        secret = (gateway_secret if gateway_secret is not None else os.getenv("OPSAGENT_GATEWAY_SECRET") or "").strip()
        if not secret:
            raise RuntimeError("Thiếu biến môi trường OPSAGENT_GATEWAY_SECRET (fail-closed).")
        resolved_url = (api_url or os.getenv("OPSAGENT_API_URL", "http://127.0.0.1:8000")).strip()
        api_client = InternalApiClient(base_url=resolved_url, gateway_secret=secret)

    msg_notifier = notifier
    if msg_notifier is None and token:
        msg_notifier = ChatMessenger(gw, transport=httpx_telegram_transport(token))
    if msg_notifier is not None:
        configure_default_messenger(msg_notifier)

    handlers = TelegramBotHandlers(gw, api_client, notifier=msg_notifier)
    app = ApplicationBuilder().token(token).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", handlers.start_command))
    app.add_handler(CommandHandler("help", handlers.help_command))
    app.add_handler(CommandHandler("status", handlers.status_command))
    app.add_handler(CommandHandler("approvals", handlers.approvals_command))
    app.add_handler(CommandHandler("duyet", handlers.approvals_command))
    app.add_handler(CallbackQueryHandler(handlers.handle_approval_callback, pattern=f"^{CALLBACK_PREFIX}:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.handle_message))
    return app, handlers


def run_polling(token: str | None = None, **kwargs: Any) -> None:
    bot_token = token or os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Thiếu biến môi trường TELEGRAM_BOT_TOKEN.")
    app, _ = build_telegram_app(bot_token, **kwargs)
    app.run_polling()
