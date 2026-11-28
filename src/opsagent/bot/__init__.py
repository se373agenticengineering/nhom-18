"""Adapter Telegram bot (chỉ gọi API nội bộ, không gọi trực tiếp LLM hay DB nghiệp vụ)."""

from opsagent.bot.app import build_telegram_app, run_polling
from opsagent.bot.client import ApiError, InternalApiClient
from opsagent.bot.handlers import TelegramBotHandlers
from opsagent.bot.notify import (
    MAX_MESSAGES_PER_MINUTE,
    ChatMessenger,
    RateLimitError,
    RecipientDeniedError,
    SendError,
    build_approval_keyboard,
    format_approval_text,
    parse_approval_callback,
    send_chat_message,
)

__all__ = [
    "ApiError",
    "ChatMessenger",
    "InternalApiClient",
    "MAX_MESSAGES_PER_MINUTE",
    "RateLimitError",
    "RecipientDeniedError",
    "SendError",
    "TelegramBotHandlers",
    "build_approval_keyboard",
    "build_telegram_app",
    "format_approval_text",
    "parse_approval_callback",
    "run_polling",
    "send_chat_message",
]
