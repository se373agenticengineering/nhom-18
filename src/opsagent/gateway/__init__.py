"""Gateway xác thực kênh chat và ánh xạ danh tính (UC-09, contracts §1)."""

from opsagent.gateway.telegram import (
    DEFAULT_EMPLOYEES_PATH,
    DEFAULT_MAPPING_PATH,
    TelegramGateway,
    UnknownIdentityError,
    gateway_identity_provider,
)

__all__ = [
    "DEFAULT_EMPLOYEES_PATH",
    "DEFAULT_MAPPING_PATH",
    "TelegramGateway",
    "UnknownIdentityError",
    "gateway_identity_provider",
]
