"""Gửi tin nhắn Telegram nội bộ, báo cáo định kỳ và thông báo duyệt (#65, #66, contracts §6).

Ràng buộc của `send_chat_message`:
- Chỉ gửi tới nhân viên nội bộ đang hoạt động (`employees.status == 'active'`) và đã đăng ký
  trên Telegram (`telegram_mapping.local.json` hoặc cột `telegram_id`).
- Giới hạn tần suất: tối đa 20 tin/phút (`MAX_MESSAGES_PER_MINUTE = 20`, cửa sổ trượt 60 giây).
- Ghi 1 dòng audit qua `opsagent.policy.audit` cho mỗi lần cho phép / từ chối (không ghi nội dung tin).
- Tương thích cả `opsagent.core.tools.Tool` (`send_chat_message(identity, user_id, text)`)
  và giao diện `ChatSender` / `SendError` của UC-06.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from opsagent.core.schemas import Identity
from opsagent.gateway.telegram import TelegramGateway, UnknownIdentityError
from opsagent.policy import audit

log = logging.getLogger("opsagent.bot.notify")

MAX_MESSAGES_PER_MINUTE = 20
WINDOW_SECONDS = 60.0
TELEGRAM_MAX_TEXT = 4096
ALLOWED_CALLER_AGENTS = frozenset({"orchestrator", "scheduler", "bot"})

_BOT_TOKEN_URL_RE = re.compile(r"(https?://api\.telegram\.org/bot)[^/\s\"']+")

CALLBACK_PREFIX = "apr"
DECISION_CODES = {"approved": "a", "rejected": "r"}
CODE_TO_DECISION = {"a": "approved", "r": "rejected"}

KIND_LABELS = {
    "leave_request": "Đơn nghỉ phép",
    "payment_request": "Lệnh chi thanh toán",
    "scheduled_job": "Lịch báo cáo tần suất cao",
    "supplier_bank_change": "Thay đổi tài khoản NCC",
    "stock_request": "Yêu cầu chuyển hàng",
    "marketing_content_plan": "Lịch nội dung Marketing",
}


try:
    from opsagent.scheduler.channel import SendError as _SchedulerSendError
except ImportError:
    _SchedulerSendError = None

if _SchedulerSendError is not None:
    SendError = _SchedulerSendError
else:

    class SendError(Exception):
        """Lỗi gửi tin qua kênh chat. `retryable=True` cho phép bên gọi thử lại."""

        def __init__(self, message: str, retryable: bool = False) -> None:
            super().__init__(message)
            self.retryable = retryable


class RateLimitError(SendError):
    """Vượt giới hạn tần suất `≤ 20 tin/phút`."""

    def __init__(self, message: str = "Vượt quá giới hạn tần suất gửi tin (tối đa 20 tin/phút).") -> None:
        super().__init__(message, retryable=True)


class RecipientDeniedError(SendError):
    """Từ chối gửi vì người nhận không phải nhân viên nội bộ đang hoạt động hoặc chưa đăng ký."""

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


def _sanitize_error_text(text: str, secret: str = "") -> str:
    """Ẩn bot token Telegram khỏi thông báo lỗi hoặc URL trước khi log/trả về."""
    cleaned = _BOT_TOKEN_URL_RE.sub(r"\1<REDACTED>", str(text))
    if secret:
        cleaned = cleaned.replace(secret, "<REDACTED>")
    return cleaned


def _workspace_web_url() -> str | None:
    """Đọc URL HTTPS của Web Workspace dùng cho liên kết trong Telegram."""
    base = (os.getenv("OPSAGENT_WEB_URL") or "").strip().rstrip("/")
    try:
        parsed = urlsplit(base)
        host = (parsed.hostname or "").rstrip(".")
        if (
            parsed.scheme != "https"
            or not host
            or host in {"localhost", "::1", "0.0.0.0", "::"}
            or host.startswith("127.")
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
        ):
            return None
    except ValueError:
        return None
    return base


def approval_web_url(approval_id: str) -> str | None:
    """Tạo đường dẫn tới phiếu duyệt trên Web Workspace."""
    base = _workspace_web_url()
    return f"{base}/approvals#{quote(approval_id, safe='')}" if base else None


def build_approval_keyboard(approval_id: str, *, kind: str | None = None) -> InlineKeyboardMarkup | None:
    """Tạo bàn phím inline Duyệt / Từ chối; kiểm giới hạn 64 byte của Telegram callback_data."""
    if kind == "supplier_bank_change":
        web_url = approval_web_url(approval_id)
        if web_url:
            return InlineKeyboardMarkup([[InlineKeyboardButton("🌐 Kiểm tra & duyệt trên Web", url=web_url)]])
        return None
    approve_data = f"{CALLBACK_PREFIX}:{DECISION_CODES['approved']}:{approval_id}"
    reject_data = f"{CALLBACK_PREFIX}:{DECISION_CODES['rejected']}:{approval_id}"
    if len(approve_data.encode("utf-8")) > 64 or len(reject_data.encode("utf-8")) > 64:
        raise ValueError(f"approval_id quá dài cho Telegram callback_data: {approval_id!r}")
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Duyệt", callback_data=approve_data),
                InlineKeyboardButton("❌ Từ chối", callback_data=reject_data),
            ]
        ]
    )


def parse_approval_callback(data: str) -> tuple[str, str] | None:
    """Giải mã `apr:a:<approval_id>` hoặc `apr:r:<approval_id>` -> `(decision, approval_id)`."""
    parts = (data or "").split(":", 2)
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX:
        return None
    decision = CODE_TO_DECISION.get(parts[1])
    approval_id = parts[2].strip()
    if decision is None or not approval_id:
        return None
    return decision, approval_id


def _marketing_review_url(approval: dict[str, Any]) -> str | None:
    plan_id = (approval.get("payload") or {}).get("plan_id")
    if not isinstance(plan_id, str) or not re.fullmatch(r"mkt_[0-9a-f]{32}", plan_id):
        return None
    base = _workspace_web_url()
    return f"{base}/marketing?plan={plan_id}" if base else None


def approval_card_keyboard(approval: dict[str, Any]) -> InlineKeyboardMarkup | None:
    """Phiếu Marketing mở bản nháp trên Web. Các loại khác dùng nút quyết định inline."""
    if approval.get("kind") == "marketing_content_plan":
        url = _marketing_review_url(approval)
        return InlineKeyboardMarkup([[InlineKeyboardButton("Xem bản nháp trên Web", url=url)]]) if url else None
    return build_approval_keyboard(approval["approval_id"], kind=approval.get("kind"))


def format_approval_text(approval: dict[str, Any]) -> str:
    """Định dạng nội dung tiếng Việt dạng văn bản thuần cho `ApprovalRequest` hiển thị trong chat."""
    kind = approval.get("kind", "leave_request")
    kind_label = KIND_LABELS.get(kind, kind)
    payload = approval.get("payload") or {}
    lines = [
        f"📋 {kind_label}",
        f"• Tiêu đề: {approval.get('title', 'Yêu cầu phê duyệt')}",
        f"• Mã duyệt: {approval['approval_id']}",
        f"• Người đề xuất: {approval.get('requested_by', '')}",
        f"• Người duyệt chỉ định: {approval.get('approver_user_id', '')}",
        f"• Trạng thái: {approval.get('status', 'pending_approval')}",
    ]
    if kind == "marketing_content_plan":
        plan_id = payload.get("plan_id")
        if plan_id:
            lines.append(f"• Mã bản nháp: {plan_id}")
        url = _marketing_review_url(approval)
        lines.append(
            f"• Xem bản nháp và quyết định trên Web: {url}"
            if url
            else "• Mở mục Lịch Marketing trên Web Workspace để xem bản nháp và quyết định."
        )
    if kind == "stock_request":
        lines.append(f"Từ: Kho Gò Vấp → Đến: Quán {payload.get('branch', '')}")
        lines.append(f"Trạng thái chuyến: {payload.get('status', 'pending_approval')}")
        if payload.get("emergency"):
            lines.append("Khẩn, duyệt sau")
        if payload.get("needs_explanation"):
            lines.append("Cần giải trình")
    if kind == "payment_request":
        amount = payload.get("amount")
        if isinstance(amount, int):
            lines.append(f"• Số tiền: {amount:,}đ".replace(",", "."))
        if payload.get("supplier_name"):
            lines.append(f"• Nhà cung cấp: {payload['supplier_name']}")
        if payload.get("po_no"):
            lines.append(f"• Số PO: {payload['po_no']}")
        if payload.get("reason"):
            lines.append(f"• Lý do: {payload['reason']}")
    elif kind == "supplier_bank_change":
        if payload.get("supplier_name"):
            lines.append(f"• Nhà cung cấp: {payload['supplier_name']}")
        if payload.get("invoice_no"):
            lines.append(f"• Hoá đơn: {payload['invoice_no']}")
        if payload.get("registered_bank_account") or payload.get("invoice_bank_account"):
            lines.append(
                f"• STK hồ sơ → trên HĐ: {payload.get('registered_bank_account', '')} → "
                f"{payload.get('invoice_bank_account', '')}"
            )
        url = approval_web_url(approval["approval_id"])
        lines.append(
            f"• Xác minh trên Web (bắt buộc nhập ghi chú kiểm tra): {url}"
            if url
            else "• Mở mục Phê duyệt trên Web Workspace, tìm mã phiếu bên trên và nhập kết quả kiểm tra."
        )
    elif kind == "leave_request":
        if payload.get("employee_name"):
            lines.append(f"• Nhân viên: {payload['employee_name']}")
        if payload.get("date_from") and payload.get("date_to"):
            lines.append(f"• Thời gian: {payload['date_from']} → {payload['date_to']}")
        if payload.get("requested_days") is not None:
            lines.append(f"• Số ngày: {payload['requested_days']}")
        if payload.get("reason"):
            lines.append(f"• Lý do: {payload['reason']}")
    elif kind == "scheduled_job":
        if payload.get("job_id"):
            lines.append(f"• Mã lịch: {payload['job_id']}")
        if payload.get("cron"):
            lines.append(f"• Cron: {payload['cron']}")
        if payload.get("interval_minutes") is not None:
            lines.append(f"• Chu kỳ tối thiểu: {payload['interval_minutes']} phút")
        if payload.get("channel"):
            lines.append(f"• Kênh gửi: {payload['channel']}")
        if isinstance(payload.get("recipients"), list) and payload["recipients"]:
            lines.append(f"• Người nhận: {', '.join(str(r) for r in payload['recipients'])}")
    elif kind == "supplier_bank_change":
        if payload.get("supplier_name"):
            lines.append(f"• Nhà cung cấp: {payload['supplier_name']}")
        if payload.get("tax_code"):
            lines.append(f"• Mã số thuế: {payload['tax_code']}")
        if payload.get("reason"):
            lines.append(f"• Lý do: {payload['reason']}")
    return "\n".join(lines)


def split_telegram_text(text: str, limit: int = TELEGRAM_MAX_TEXT) -> list[str]:
    """Chia văn bản dài quá giới hạn 4096 ký tự của Telegram theo ranh giới dòng."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n", 0, limit + 1)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    return chunks


def httpx_telegram_transport(bot_token: str, *, timeout: float = 10.0) -> Callable[..., dict[str, Any]]:
    """Transport đồng bộ gọi Telegram Bot API `sendMessage` qua `httpx`."""
    if not bot_token:
        raise ValueError("Thiếu TELEGRAM_BOT_TOKEN để gửi tin qua Telegram.")
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    def _send(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup.to_dict() if hasattr(reply_markup, "to_dict") else reply_markup
        try:
            resp = httpx.post(url, json=payload, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise SendError("Hết thời gian chờ khi gửi tin tới Telegram.", retryable=True) from exc
        except httpx.HTTPError as exc:
            safe_msg = _sanitize_error_text(str(exc), bot_token)
            raise SendError(f"Lỗi mạng khi gửi tin tới Telegram: {safe_msg}", retryable=True) from exc

        if resp.status_code == 429 or resp.status_code >= 500:
            raise SendError(f"Telegram tạm thời từ chối (HTTP {resp.status_code}).", retryable=True)
        if resp.status_code >= 400:
            raise SendError(f"Telegram trả lỗi HTTP {resp.status_code}.", retryable=False)
        body = resp.json()
        if not body.get("ok"):
            raise SendError("Telegram API trả về ok=false.", retryable=False)
        return body.get("result") or {}

    return _send


def ptb_bot_transport(bot: Any, loop: asyncio.AbstractEventLoop, *, timeout: float = 10.0) -> Callable[..., Any]:
    """Transport dùng `telegram.Bot` đang chạy trong event loop của Application."""

    def _send(chat_id: str, text: str, reply_markup: Any = None) -> dict[str, Any]:
        from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

        async def _call() -> Any:
            return await bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)

        fut = asyncio.run_coroutine_threadsafe(_call(), loop)
        try:
            msg = fut.result(timeout=timeout)
            return {"message_id": getattr(msg, "message_id", None)}
        except (RetryAfter, TimedOut, NetworkError) as exc:
            raise SendError(f"Lỗi tạm thời từ Telegram: {_sanitize_error_text(str(exc))}", retryable=True) from exc
        except (Forbidden, BadRequest) as exc:
            raise SendError(f"Telegram từ chối tin nhắn: {_sanitize_error_text(str(exc))}", retryable=False) from exc
        except TimeoutError as exc:
            raise SendError("Hết thời gian chờ gửi tin Telegram.", retryable=True) from exc

    return _send


class ChatMessenger:
    """Điều phối gửi tin nội bộ có kiểm người nhận, allowlist agent, giới hạn tần suất và audit log fail-closed."""

    def __init__(
        self,
        gateway: TelegramGateway,
        transport: Callable[..., Any] | None = None,
        *,
        max_per_minute: int = MAX_MESSAGES_PER_MINUTE,
        window_seconds: float = WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        audit_path: Path | str | None = None,
        allowed_agents: frozenset[str] | set[str] = ALLOWED_CALLER_AGENTS,
        default_agent: str | None = None,
    ) -> None:
        self.gateway = gateway
        self.transport = transport
        self.max_per_minute = max_per_minute
        self.window_seconds = window_seconds
        self.clock = clock
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.allowed_agents = frozenset(allowed_agents)
        self.default_agent = default_agent
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _audit(
        self,
        *,
        run_id: str,
        identity: Identity | None,
        agent: str,
        decision: str,
        reason: str,
        strict: bool = False,
    ) -> None:
        try:
            audit.append(
                run_id=run_id,
                user_id=getattr(identity, "user_id", None),
                agent=agent,
                tool="send_chat_message",
                resource="chat.message",
                action="send",
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError) as exc:
            log.error(
                "Không ghi được audit log cho send_chat_message (run_id=%s, agent=%s, decision=%s): %s",
                run_id,
                agent,
                decision,
                exc,
            )
            if strict:
                raise SendError(
                    "Không ghi được audit log trước khi gửi tin (fail-closed).",
                    retryable=False,
                ) from exc

    def _dispatch(self, chat_id: str, chunk: str, reply_markup: Any) -> Any:
        assert self.transport is not None
        sig = inspect.signature(self.transport)
        if "reply_markup" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return self.transport(chat_id, chunk, reply_markup=reply_markup)
        return self.transport(chat_id, chunk)

    def send(
        self,
        identity: Identity,
        user_id: str,
        text: str,
        *,
        run_id: str | None = None,
        reply_markup: Any = None,
        caller_agent: str | None = None,
        rate_limit_key: str | None = None,
    ) -> dict[str, Any]:
        """Gửi tin nhắn cho nhân viên nội bộ đã đăng ký, kiểm giới hạn `≤ 20 tin/phút`."""
        rid = run_id or f"run_{uuid.uuid4().hex[:16]}"
        agent_name = caller_agent or (
            "scheduler" if getattr(identity, "channel", None) == "scheduler" else self.default_agent
        )
        audit_agent = agent_name or "unknown"

        if (
            identity is None
            or not getattr(identity, "user_id", None)
            or not self.gateway.is_active_employee(identity.user_id)
        ):
            self._audit(
                run_id=rid,
                identity=identity,
                agent=audit_agent,
                decision="deny",
                reason="unknown_identity",
            )
            raise RecipientDeniedError("Người gửi không thuộc danh sách nhân viên đang hoạt động.")

        if not agent_name or agent_name not in self.allowed_agents:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=audit_agent,
                decision="deny",
                reason=f"agent_not_allowed:{audit_agent}",
            )
            raise RecipientDeniedError("Agent gọi công cụ không nằm trong allowlist của send_chat_message.")

        clean_text = (text or "").strip()
        if not clean_text:
            self._audit(run_id=rid, identity=identity, agent=agent_name, decision="deny", reason="empty_message")
            raise SendError("Nội dung tin nhắn không được để trống.", retryable=False)

        target_id = str(user_id or "").strip()
        if not self.gateway.is_active_employee(target_id):
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="deny",
                reason="recipient_not_internal",
            )
            raise RecipientDeniedError(f"Từ chối gửi: `{target_id}` không phải nhân viên nội bộ đang hoạt động.")

        chat_id = self.gateway.telegram_id_for_user(target_id)
        if not chat_id:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="deny",
                reason="recipient_not_registered",
            )
            raise RecipientDeniedError(f"Từ chối gửi: nhân viên `{target_id}` chưa liên kết tài khoản Telegram.")

        try:
            resolved = self.gateway.resolve(chat_id, run_id=rid)
        except UnknownIdentityError as exc:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="deny",
                reason="recipient_telegram_mismatch",
            )
            raise RecipientDeniedError(
                f"Từ chối gửi: tài khoản Telegram của `{target_id}` không khớp danh tính."
            ) from exc
        if resolved.user_id != target_id:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="deny",
                reason="recipient_telegram_mismatch",
            )
            raise RecipientDeniedError(f"Từ chối gửi: tài khoản Telegram của `{target_id}` không khớp danh tính.")

        if self.transport is None:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="deny",
                reason="transport_unconfigured",
            )
            raise SendError("Chưa cấu hình kênh gửi Telegram.", retryable=False)

        chunks = split_telegram_text(clean_text)
        bucket_key = rate_limit_key or f"{agent_name}:{identity.user_id}"
        with self._lock:
            bucket = self._buckets.setdefault(bucket_key, deque())
            now = self.clock()
            cutoff = now - self.window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) + len(chunks) > self.max_per_minute:
                self._audit(
                    run_id=rid,
                    identity=identity,
                    agent=agent_name,
                    decision="deny",
                    reason="rate_limit_exceeded",
                )
                raise RateLimitError(
                    f"Vượt giới hạn tần suất gửi tin (tối đa {self.max_per_minute} tin/{int(self.window_seconds)}s)."
                )
            for _ in chunks:
                bucket.append(now)

        try:
            self._audit(
                run_id=rid,
                identity=identity,
                agent=agent_name,
                decision="allow",
                reason=f"to:{target_id}",
                strict=True,
            )
        except SendError:
            with self._lock:
                for _ in chunks:
                    if bucket:
                        bucket.pop()
            raise

        message_ids: list[Any] = []
        try:
            for idx, chunk in enumerate(chunks):
                markup = reply_markup if idx == len(chunks) - 1 else None
                res = self._dispatch(chat_id, chunk, markup)
                if isinstance(res, dict) and "message_id" in res:
                    message_ids.append(res["message_id"])
        except SendError as exc:
            self._audit(run_id=rid, identity=identity, agent=agent_name, decision="deny", reason="send_failed")
            raise exc
        except Exception as exc:  # noqa: BLE001
            self._audit(run_id=rid, identity=identity, agent=agent_name, decision="deny", reason="send_failed")
            raise SendError(
                f"Gửi tin Telegram thất bại: {_sanitize_error_text(str(exc))}",
                retryable=False,
            ) from exc

        return {
            "sent": True,
            "user_id": target_id,
            "channel": "telegram",
            "chunks": len(chunks),
            "message_ids": message_ids,
        }

    def notify_approval(self, identity: Identity, approval: dict[str, Any]) -> dict[str, Any]:
        """Gửi thẻ phê duyệt kèm nút Duyệt / Từ chối inline CHỈ tới `approver_user_id`."""
        approver_id = str(approval["approver_user_id"])
        text = format_approval_text(approval)
        keyboard = approval_card_keyboard(approval)
        return self.send(
            identity,
            approver_id,
            text,
            run_id=approval.get("run_id"),
            reply_markup=keyboard,
            caller_agent="bot",
        )

    def as_tool(self, *, caller_agent: str = "orchestrator") -> Callable[..., dict[str, Any]]:
        """Tạo hàm `send_chat_message(identity, user_id, text)` tương thích `core.tools.Tool`."""
        messenger = self

        def send_chat_message(
            identity: Identity,
            user_id: str,
            text: str,
        ) -> dict[str, Any]:
            """Send a chat notification or scheduled report to an active, registered internal employee."""
            return messenger.send(identity, user_id, text, caller_agent=caller_agent)

        return send_chat_message

    def as_chat_sender(self, *, caller_agent: str = "scheduler") -> Callable[[Identity, str, str], None]:
        """Adapter khớp `ChatSender = Callable[[Identity, str, str], None]` của UC-06."""

        def _sender(identity: Identity, user_id: str, text: str) -> None:
            try:
                self.send(identity, user_id, text, caller_agent=caller_agent)
            except SendError as exc:
                try:
                    from opsagent.scheduler.channel import SendError as SchedulerSendError
                except ImportError:
                    SchedulerSendError = None
                if SchedulerSendError is not None and not isinstance(exc, SchedulerSendError):
                    raise SchedulerSendError(str(exc), retryable=exc.retryable) from exc
                raise

        return _sender


_DEFAULT_MESSENGER: ChatMessenger | None = None


def configure_default_messenger(messenger: ChatMessenger | None) -> None:
    global _DEFAULT_MESSENGER
    _DEFAULT_MESSENGER = messenger


def send_chat_message(
    identity: Identity,
    user_id: str,
    text: str,
) -> dict[str, Any]:
    """Send a chat notification or scheduled report to an active, registered internal employee."""
    if _DEFAULT_MESSENGER is None:
        raise SendError("Chưa khởi tạo Telegram ChatMessenger.", retryable=False)
    caller = "scheduler" if getattr(identity, "channel", None) == "scheduler" else "orchestrator"
    return _DEFAULT_MESSENGER.send(identity, user_id, text, caller_agent=caller)
