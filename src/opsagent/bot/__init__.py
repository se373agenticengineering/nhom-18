"""Adapter Telegram bot (chỉ gọi API nội bộ, không gọi trực tiếp LLM hay DB nghiệp vụ)."""

from opsagent.bot.app import build_telegram_app, run_polling
from opsagent.bot.client import ApiError, ApiNetworkError, InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import (
    build_approval_keyboard,
    format_approval_text,
    parse_approval_callback,
    split_telegram_text,
)

__all__ = [
    "ApiError",
    "ApiNetworkError",
    "InternalApiClient",
    "TelegramBotHandlers",
    "build_approval_keyboard",
    "build_telegram_app",
    "format_approval_text",
    "parse_approval_callback",
    "run_polling",
    "split_telegram_text",
]
