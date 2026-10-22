
"""Harness tự trích memory từ transcript cuối session (out-of-band curation)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from agent.llm_client import LLMClient
from agent.types import Message

from .store import MemoryStore

logger = logging.getLogger(__name__)

EXTRACT_PROMPT = """Đọc transcript và liệt kê quy ước/quyết định dự án MỚI được chốt hoặc THAY ĐỔI.
Bỏ qua câu hỏi, thử nghiệm, ý kiến chưa chốt. Memory hiện có:
{existing}

Trả về DUY NHẤT JSON: {{"ops": [{{"op": "add", "topic": "...", "key": "...", "value": "..."}},
{{"op": "supersede", "old_id": 3, "value": "...", "reason": "..."}}]}}"""


@dataclass
class MemoryOp:
    op: str  # add | supersede
    topic: str | None = None
    key: str | None = None
    value: str = ""
    old_id: int | None = None
    reason: str | None = None


def _message_text(message: Any) -> str:
    """Đọc nội dung Message dạng dict hoặc object."""
    if isinstance(message, dict):
        content = message.get("content", "")
        role = message.get("role", "unknown")
    else:
        content = getattr(message, "content", "")
        role = getattr(message, "role", "unknown")

    if isinstance(content, str):
        return f"{role}: {content}"
    return f"{role}: {json.dumps(content, ensure_ascii=False, default=str)}"


def _response_text(response: Any) -> str:
    """Lấy nội dung text từ các dạng LLMResponse phổ biến."""
    if isinstance(response, str):
        return response

    if isinstance(response, dict):
        content = response.get("content")
        if isinstance(content, str):
            return content
        message = response.get("message")
    else:
        content = getattr(response, "content", None)
        if isinstance(content, str):
            return content
        message = getattr(response, "message", None)

    if isinstance(message, dict):
        content = message.get("content")
    else:
        content = getattr(message, "content", None)

    return content if isinstance(content, str) else ""


def _parse_json(text: str) -> dict[str, Any] | None:
    """Parse JSON, chấp nhận cả trường hợp model bọc JSON trong code fence."""
    text = text.strip()

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None

    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        return None

    return data


def extract_ops(
    client: LLMClient,
    transcript: list[Message],
    store: MemoryStore,
) -> list[MemoryOp]:
    """Gọi LLM một lần; JSON lỗi hoặc schema không hợp lệ thì trả []."""
    existing = [
        {
            "id": item.id,
            "topic": item.topic,
            "key": item.key,
            "value": item.value,
        }
        for item in store.active()
    ]

    prompt = EXTRACT_PROMPT.format(
        existing=json.dumps(existing, ensure_ascii=False)
    )
    transcript_text = "\n".join(_message_text(m) for m in transcript)

    messages = [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": "Transcript cần phân tích:\n" + transcript_text,
        },
    ]

    try:
        response = client.chat(messages, tools=[])
        data = _parse_json(_response_text(response))
        if data is None:
            logger.warning("Memory extractor received invalid JSON/schema")
            return []

        ops: list[MemoryOp] = []
        for raw in data["ops"]:
            if not isinstance(raw, dict):
                continue

            op = raw.get("op")
            if op == "add":
                topic = raw.get("topic")
                key = raw.get("key")
                value = raw.get("value")
                if all(
                    isinstance(v, str) and v.strip()
                    for v in (topic, key, value)
                ):
                    ops.append(
                        MemoryOp(
                            op="add",
                            topic=topic.strip(),
                            key=key.strip(),
                            value=value.strip(),
                        )
                    )

            elif op == "supersede":
                old_id = raw.get("old_id")
                value = raw.get("value")
                reason = raw.get("reason")
                if (
                    isinstance(old_id, int)
                    and not isinstance(old_id, bool)
                    and isinstance(value, str)
                    and value.strip()
                    and isinstance(reason, str)
                    and reason.strip()
                ):
                    ops.append(
                        MemoryOp(
                            op="supersede",
                            old_id=old_id,
                            value=value.strip(),
                            reason=reason.strip(),
                        )
                    )

        return ops

    except Exception:
        # Extractor là lưới an toàn; không làm crash việc kết thúc session.
        logger.exception("Memory extraction failed")
        return []


def apply_ops(
    store: MemoryStore,
    ops: list[MemoryOp],
    session_id: str,
) -> list[int]:
    """Áp dụng ops hợp lệ với source='extractor'; trả ID bản ghi mới."""
    created_ids: list[int] = []

    for op in ops:
        try:
            if op.op == "add":
                if not op.topic or not op.key or not op.value.strip():
                    continue

                # Ghi cùng giá trị active là thao tác no-op.
                previous = next(
                    (
                        item
                        for item in store.active(op.topic)
                        if item.key == op.key.strip().lower()
                    ),
                    None,
                )
                if previous is not None and previous.value == op.value.strip():
                    continue

                item = store.add(
                    topic=op.topic,
                    key=op.key,
                    value=op.value,
                    source="extractor",
                    session_id=session_id,
                )

                if previous is None or previous.value != item.value:
                    created_ids.append(item.id)

            elif op.op == "supersede":
                if op.old_id is None or not op.value.strip() or not op.reason:
                    continue

                old = store.get(op.old_id)
                if old is None or old.status != "active":
                    logger.warning(
                        "Extractor skipped invalid old_id=%s", op.old_id
                    )
                    continue

                # Không tạo phiên bản mới nếu giá trị không đổi.
                if old.value == op.value.strip():
                    continue

                item = store.supersede(
                    old_id=op.old_id,
                    new_value=op.value,
                    reason=op.reason,
                    source="extractor",
                    session_id=session_id,
                )
                created_ids.append(item.id)

            else:
                logger.warning("Extractor skipped unknown op=%r", op.op)

        except (ValueError, TypeError) as exc:
            logger.warning("Extractor skipped invalid operation: %s", exc)

    return created_ids
