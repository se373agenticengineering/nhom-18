"""Handler Telegram cho bot Gỗ Mộc (#64 adapter gọi API nội bộ, #65 nút Duyệt/Từ chối inline).

Bot hoàn toàn là adapter mỏng:
1. Xác thực người dùng bằng `TelegramGateway.resolve(from.id)` (không tin tên hiển thị hay tin nhắn).
2. Giao việc qua API nội bộ `/runs` + lắng nghe tiến trình SSE `/runs/{id}/events`.
3. Hiển thị nút inline Duyệt/Từ chối chỉ cho `approver_user_id` và gọi `/approvals/{id}/decision`.
   - Phạm vi đẩy thẻ chủ động: thẻ duyệt tự động gửi tới `approver_user_id` với các yêu cầu
     phát sinh từ lượt chạy khởi tạo trên Telegram; yêu cầu tạo từ Web hoặc từ Scheduler (UC-06)
     được người duyệt xem và xử lý qua lệnh `/approvals` trên bot hoặc hàng đợi `/approvals` trên Web.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx
from telegram import Update
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from opsagent.bot.client import ApiError, InternalApiClient
from opsagent.bot.notify import (
    ChatMessenger,
    SendError,
    approval_card_keyboard,
    approval_web_url,
    format_approval_text,
    parse_approval_callback,
    split_telegram_text,
)
from opsagent.core.schemas import Identity
from opsagent.gateway.telegram import TelegramGateway, UnknownIdentityError
from opsagent.gateway.telegram_links import LINK_PREFIX, LinkError, TelegramLinks

log = logging.getLogger("opsagent.bot")
NETWORK_BUSY_MSG = "Hệ thống đang bận, vui lòng thử lại sau."


def _extract_answer(data: dict[str, Any]) -> tuple[str, str | None]:
    """Rút gọn câu trả lời tiếng Việt và `approval_id` (nếu có) từ sự kiện `run_finished`."""
    approval_id = data.get("approval_id")
    if not approval_id and isinstance(data.get("pending_approvals"), list) and data["pending_approvals"]:
        approval_id = data["pending_approvals"][0]

    answer = data.get("answer")
    if isinstance(answer, str) and answer.strip():
        return answer.strip(), approval_id

    output = data.get("output")
    if isinstance(output, dict):
        if isinstance(output.get("summary"), str) and output["summary"].strip():
            return output["summary"].strip(), approval_id
        if "recommendation" in output:
            rec = output.get("recommendation")
            days = output.get("requested_days")
            reason = output.get("reason") or output.get("explanation") or ""
            text = f"Đề xuất đơn nghỉ phép: {rec}"
            if days is not None:
                text += f" ({days} ngày)"
            if reason:
                text += f" — {reason}"
            return text, approval_id
        if "anomalies" in output:
            return f"Hoàn tất rà soát chấm công: phát hiện {len(output['anomalies'])} bất thường.", approval_id

    return "Đã xử lý xong yêu cầu.", approval_id


def _format_answer_with_approval(answer: str, approval_id: str | None) -> str:
    """Đảm bảo `approval_id` (nếu có) luôn hiện diện rõ ràng trong câu trả lời cuối."""
    if approval_id and approval_id not in answer:
        return f"{answer}\nMã phê duyệt: {approval_id}"
    return answer


async def _safe_edit(
    message: Any,
    text: str,
    reply_markup: Any = None,
    *,
    ignore_retry_after: bool = False,
) -> None:
    chunks = split_telegram_text(text)
    try:
        await message.edit_text(chunks[0], reply_markup=reply_markup if len(chunks) == 1 else None)
    except RetryAfter as exc:
        if ignore_retry_after:
            log.warning("Bị Telegram giới hạn tần suất sửa tin nhắn (%s); bỏ qua cập nhật trung gian.", exc)
            return
        raise
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise
    for idx, extra in enumerate(chunks[1:], start=1):
        markup = reply_markup if idx == len(chunks) - 1 else None
        await message.reply_text(extra, reply_markup=markup)


class TelegramBotHandlers:
    """Tập handler bất đồng bộ cho `python-telegram-bot` v21+."""

    def __init__(
        self,
        gateway: TelegramGateway,
        api: InternalApiClient,
        *,
        notifier: ChatMessenger | None = None,
        progress_edit_interval_s: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.gateway = gateway
        self.api = api
        self.notifier = notifier
        self.progress_edit_interval_s = progress_edit_interval_s
        self._clock = clock
        # Bộ nhớ chống gửi trùng thông báo quyết định theo tiến trình (giới hạn 1024 mục cho phạm vi demo;
        # trạng thái này mất khi khởi động lại bot nên không thay thế được cơ chế chống gửi trùng bền vững).
        self._notified_decisions: deque[tuple[str, str]] = deque(maxlen=1024)

    def _resolve_user(self, user: Any, message_text: str | None = None) -> Identity:
        uid = getattr(user, "id", None)
        profile = (
            {
                "first_name": getattr(user, "first_name", None),
                "last_name": getattr(user, "last_name", None),
                "username": getattr(user, "username", None),
            }
            if user is not None
            else None
        )
        return self.gateway.resolve(uid, profile=profile, message=message_text)

    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if msg is None:
            return
        args = getattr(context, "args", None) or []
        if len(args) == 1 and args[0].startswith(LINK_PREFIX) and (msg.text or "").startswith("/start"):
            chat = update.effective_chat
            user = update.effective_user
            if chat is None or chat.type != "private" or user is None:
                await msg.reply_text("Hãy mở liên kết trong cuộc trò chuyện riêng với bot.")
                return
            try:
                links = TelegramLinks(self.gateway, self.gateway.db_path)
                await asyncio.to_thread(links.redeem, args[0], user.id)
            except LinkError as exc:
                await msg.reply_text(str(exc))
                return
            await msg.reply_text("Đã liên kết Telegram với hồ sơ nhân viên của bạn.")
            return
        try:
            identity = self._resolve_user(update.effective_user, msg.text)
        except UnknownIdentityError as exc:
            await msg.reply_text(exc.message)
            return
        await msg.reply_text(
            f"Xin chào {identity.user_id} (phòng {identity.department}, vai trò {identity.role}).\n"
            "Hãy nhắn yêu cầu công việc (tồn kho, quy định SOP, đơn nghỉ phép…) hoặc dùng:\n"
            "• /approvals — xem danh sách yêu cầu chờ duyệt\n"
            "• /status <run_id> — kiểm tra trạng thái lượt chạy",
        )

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.start_command(update, context)

    async def status_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if msg is None:
            return
        try:
            identity = self._resolve_user(update.effective_user, msg.text)
        except UnknownIdentityError as exc:
            await msg.reply_text(exc.message)
            return
        args = getattr(context, "args", None) or []
        if not args:
            await msg.reply_text("Cú pháp: /status <run_id>")
            return
        run_id = args[0].strip()
        try:
            run = await self.api.get_run(identity.channel_user_id, run_id)
        except ApiError as exc:
            await msg.reply_text(f"Không tra được lượt chạy {run_id}: {exc.message}")
            return
        except httpx.HTTPError:
            await msg.reply_text(NETWORK_BUSY_MSG)
            return
        status = run.get("status", "unknown")
        result = run.get("result") or {}
        err = run.get("error") or {}
        if status == "finished" and isinstance(result, dict):
            answer, approval_id = _extract_answer(result)
            text = _format_answer_with_approval(answer, approval_id)
            await msg.reply_text(f"Trạng thái {run_id}: {status}\n{text}")
        elif status == "failed" and isinstance(err, dict):
            await msg.reply_text(f"Trạng thái {run_id}: failed\nLỗi: {err.get('message', 'Không xác định')}")
        else:
            await msg.reply_text(f"Trạng thái {run_id}: {status}")

    async def approvals_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        msg = update.effective_message
        if msg is None:
            return
        try:
            identity = self._resolve_user(update.effective_user, msg.text)
        except UnknownIdentityError as exc:
            await msg.reply_text(exc.message)
            return
        try:
            items = await self.api.list_approvals(identity.channel_user_id, status="pending_approval")
        except ApiError as exc:
            await msg.reply_text(f"Không tải được danh sách phê duyệt: {exc.message}")
            return
        except httpx.HTTPError:
            await msg.reply_text(NETWORK_BUSY_MSG)
            return
        if not items:
            await msg.reply_text("Hiện không có yêu cầu nào đang chờ duyệt.")
            return
        for item in items:
            # Nút Duyệt / Từ chối chỉ hiển thị cho đúng approver_user_id (contracts §5).
            markup = approval_card_keyboard(item) if item.get("approver_user_id") == identity.user_id else None
            await msg.reply_text(format_approval_text(item), reply_markup=markup)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        msg = update.effective_message
        if msg is None or not msg.text:
            return
        try:
            identity = self._resolve_user(update.effective_user, msg.text)
        except UnknownIdentityError as exc:
            await msg.reply_text(exc.message)
            return

        chat = getattr(update, "effective_chat", None)
        chat_id = getattr(chat, "id", None) if chat is not None else None
        thread_id = f"tg_{identity.user_id}_{chat_id}" if chat_id is not None else f"tg_{identity.user_id}"

        status_msg = await msg.reply_text("⏳ Đang gửi yêu cầu tới hệ thống...")
        try:
            created = await self.api.create_run(
                identity.channel_user_id,
                msg.text,
                inputs={"thread_id": thread_id},
            )
        except ApiError as exc:
            await _safe_edit(status_msg, f"❌ Không tạo được lượt chạy: {exc.message}")
            return
        except httpx.HTTPError:
            await _safe_edit(status_msg, f"❌ {NETWORK_BUSY_MSG}")
            return

        run_id = created["run_id"]
        steps: list[str] = []
        last_progress = ""
        last_edit_ts = float("-inf")
        final_text: str | None = None
        approval_id: str | None = None
        failed_msg: str | None = None

        try:
            async for ev in self.api.stream_run_events(identity.channel_user_id, run_id):
                etype = ev.get("event") or ev.get("type")
                data = ev.get("data") or {}
                if etype == "step":
                    name = data.get("name") or "đang xử lý"
                    if not steps or steps[-1] != name:
                        steps.append(name)
                    progress_text = f"⏳ Đang xử lý ({run_id}):\n" + "\n".join(f"• {s}" for s in steps[-5:])
                    if (
                        progress_text != last_progress
                        and (self._clock() - last_edit_ts) >= self.progress_edit_interval_s
                    ):
                        last_progress = progress_text
                        last_edit_ts = self._clock()
                        await _safe_edit(status_msg, progress_text, ignore_retry_after=True)
                elif etype == "run_finished":
                    answer, approval_id = _extract_answer(data)
                    final_text = _format_answer_with_approval(answer, approval_id)
                elif etype == "run_failed":
                    err = data.get("error") or {}
                    failed_msg = err.get("message") or "Yêu cầu xử lý thất bại."
        except ApiError as exc:
            await _safe_edit(status_msg, f"❌ Lỗi theo dõi lượt chạy ({run_id}): {exc.message}")
            return
        except httpx.HTTPError:
            await _safe_edit(status_msg, f"❌ {NETWORK_BUSY_MSG}")
            return

        if failed_msg is not None:
            await _safe_edit(status_msg, f"❌ Yêu cầu thất bại ({run_id}): {failed_msg}")
            return

        if final_text is None:
            try:
                run = await self.api.get_run(identity.channel_user_id, run_id)
            except ApiError as exc:
                await _safe_edit(status_msg, f"❌ Không lấy được kết quả lượt chạy ({run_id}): {exc.message}")
                return
            except httpx.HTTPError:
                await _safe_edit(status_msg, f"❌ {NETWORK_BUSY_MSG}")
                return
            if run.get("status") == "failed":
                err = run.get("error") or {}
                await _safe_edit(status_msg, f"❌ Yêu cầu thất bại ({run_id}): {err.get('message', '')}")
                return
            answer, approval_id = _extract_answer(run.get("result") or {})
            final_text = _format_answer_with_approval(answer, approval_id)

        reply_markup = None
        if approval_id:
            try:
                approval = await self.api.get_approval(identity.channel_user_id, approval_id)
                if approval.get("approver_user_id") == identity.user_id:
                    reply_markup = approval_card_keyboard(approval)
                    if approval.get("kind") == "marketing_content_plan":
                        final_text += "\n\n" + format_approval_text(approval)
                elif self.notifier is not None:
                    try:
                        await asyncio.to_thread(self.notifier.notify_approval, identity, approval)
                    except SendError as exc:
                        log.warning("Không gửi được thông báo duyệt %s: %s", approval_id, exc)
            except (ApiError, httpx.HTTPError) as exc:
                log.warning("Không lấy được chi tiết approval %s: %s", approval_id, exc)

        await _safe_edit(status_msg, final_text, reply_markup=reply_markup)

    async def handle_approval_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        query = update.callback_query
        if query is None:
            return
        parsed = parse_approval_callback(query.data or "")
        if parsed is None:
            await query.answer("Dữ liệu nút bấm không hợp lệ.", show_alert=True)
            return
        decision, approval_id = parsed

        try:
            identity = self._resolve_user(query.from_user)
        except UnknownIdentityError as exc:
            await query.answer(exc.message, show_alert=True)
            return

        try:
            raw = await self.api.decide_approval(identity.channel_user_id, approval_id, decision)
        except ApiError as exc:
            await query.answer(exc.message, show_alert=True)
            if exc.status_code == 409 and query.message is not None:
                await _safe_edit(
                    query.message,
                    f"{getattr(query.message, 'text', '')}\n\nℹ️ {exc.message}".strip(),
                    reply_markup=None,
                )
            elif exc.status_code == 422 and query.message is not None:
                web_url = approval_web_url(approval_id)
                destination = (
                    f"Mở trên Web: {web_url}" if web_url else f"Mở mục Phê duyệt trên Web và tìm {approval_id}."
                )
                msg_text = (f"{getattr(query.message, 'text', '')}\n\n⚠️ {exc.message} {destination}").strip()
                await _safe_edit(
                    query.message,
                    msg_text,
                    reply_markup=getattr(query.message, "reply_markup", None),
                )
            return
        except httpx.HTTPError:
            await query.answer(NETWORK_BUSY_MSG, show_alert=True)
            return

        updated = raw.get("approval") if isinstance(raw.get("approval"), dict) else raw
        if "approval_id" not in updated:
            updated = {**updated, "approval_id": approval_id}

        label = "✅ Đã duyệt" if decision == "approved" else "❌ Đã từ chối"
        await query.answer(f"{label} yêu cầu {approval_id}.")
        if query.message is not None:
            updated_text = f"{format_approval_text(updated)}\n\n{label} bởi {identity.user_id}."
            try:
                await _safe_edit(query.message, updated_text, reply_markup=None)
            except Exception as exc:  # noqa: BLE001
                log.warning("Không cập nhật được thẻ duyệt %s: %s", approval_id, exc)

        requester = updated.get("requested_by")
        transitioned = bool(raw.get("transitioned", True))
        dedup_key = (approval_id, decision)
        if (
            transitioned
            and dedup_key not in self._notified_decisions
            and self.notifier is not None
            and requester
            and requester != identity.user_id
        ):
            try:
                await asyncio.to_thread(
                    self.notifier.send,
                    identity,
                    requester,
                    f"{label} yêu cầu {approval_id} ({updated.get('title', '')}) bởi {identity.user_id}.",
                    run_id=updated.get("run_id"),
                    caller_agent="bot",
                )
                self._notified_decisions.append(dedup_key)
            except SendError as exc:
                log.warning("Không báo được kết quả duyệt cho %s: %s", requester, exc)
