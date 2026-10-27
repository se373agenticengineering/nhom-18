"""Compaction theo tầng (Challenge B1). Spec: docs/tasks/B1-compact.md

Tầng 1 prune  : tool output cũ -> placeholder archive (không gọi LLM)
Tầng 2 truncate: output dài còn lại -> giữ dòng lỗi chính
Tầng 3 checkpoint: LLM điền Checkpoint theo schema
Tầng 4 rebuild : system + checkpoint + N turn gần nhất
"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

from agent.llm_client import LLMClient, estimate_tokens
from agent.types import Message

from .archive import Archive

PROMPT_TOOL_PREFIX = "[Kết quả tool"   # prompt mode: kết quả tool là message role=user
CHECKPOINT_HEADER = "## CHECKPOINT"
_IMPORTANT = re.compile(r"ERROR|FAIL|Exception|Traceback|assert", re.IGNORECASE)
_PROMPT_TOOL_NAME = re.compile(r"^\[Kết quả tool ([^\]]+)\]\n?")


@dataclass
class Checkpoint:
    goal: str
    current_state: str
    constraints: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    failed_attempts: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    next_action: str = ""

    REQUIRED = ("goal", "current_state", "next_action")

    def to_markdown(self) -> str:
        def bullets(items: list[str]) -> str:
            return "\n".join(f"- {x}" for x in items) if items else "- (không có)"
        return (f"**Goal:** {self.goal}\n\n"
                f"**Current state:** {self.current_state}\n\n"
                f"**Constraints:**\n{bullets(self.constraints)}\n\n"
                f"**Findings:**\n{bullets(self.findings)}\n\n"
                f"**Failed attempts:**\n{bullets(self.failed_attempts)}\n\n"
                f"**Files:**\n{bullets(self.files)}\n\n"
                f"**Next action:** {self.next_action}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Checkpoint":
        def as_list(v: Any) -> list[str]:
            if v is None or v == "":
                return []
            if isinstance(v, (list, tuple)):
                return [str(x).strip() for x in v if str(x).strip()]
            return [str(v).strip()]
        return cls(goal=str(d.get("goal") or "").strip(),
                   current_state=str(d.get("current_state") or "").strip(),
                   constraints=as_list(d.get("constraints")), findings=as_list(d.get("findings")),
                   failed_attempts=as_list(d.get("failed_attempts")), files=as_list(d.get("files")),
                   next_action=str(d.get("next_action") or "").strip())


@dataclass
class CompactReport:
    reason: str               # auto_threshold | auto_tool_output | manual | milestone
    tokens_before: int
    tokens_after: int
    pruned: int               # số tool output đã archive
    checkpoint: Checkpoint | None


# ---------- helpers ----------

def is_tool_result(m: Message) -> bool:
    """Native: role=tool. Prompt mode: role=user bắt đầu bằng '[Kết quả tool'."""
    if m.get("role") == "tool":
        return True
    return m.get("role") == "user" and str(m.get("content") or "").startswith(PROMPT_TOOL_PREFIX)


def is_archived(text: str) -> bool:
    return "[archived a_" in text and "read_archive(" in text


def check_tool_pairs(history: list[Message]) -> list[str]:
    """Trả danh sách lỗi (rỗng = hợp lệ): role=tool phải đứng sau assistant có tool_call_id đó."""
    errors, open_ids = [], set()
    for i, m in enumerate(history):
        role = m.get("role")
        if role == "assistant":
            open_ids = {tc["id"] for tc in m.get("tool_calls") or []}
        elif role == "tool":
            cid = m.get("tool_call_id")
            if cid not in open_ids:
                errors.append(f"message {i}: tool_call_id={cid!r} không có assistant tool_calls đứng trước")
            open_ids.discard(cid)
        else:
            if open_ids and role != "system":
                errors.append(f"message {i}: tool_calls {sorted(open_ids)} chưa có kết quả")
            open_ids = set()
    if open_ids:
        errors.append(f"cuối history: tool_calls {sorted(open_ids)} chưa có kết quả")
    return errors


def _split_prefix(m: Message) -> tuple[str, str]:
    """Tách prefix '[Kết quả tool x]\\n' của prompt mode khỏi phần output."""
    text = str(m.get("content") or "")
    if m.get("role") == "user":
        mt = _PROMPT_TOOL_NAME.match(text)
        if mt:
            return text[:mt.end()], text[mt.end():]
    return "", text


def count_tokens(messages: list[Message]) -> int:
    """Dùng agent.llm_client.estimate_tokens (hoặc tiktoken nếu muốn chính xác hơn)."""
    return estimate_tokens(messages)


def split_turns(history: list[Message]) -> list[list[Message]]:
    """Tách history (bỏ system) thành các turn bắt đầu bằng message role=user.
    QUAN TRỌNG: không được tách assistant(tool_calls) khỏi các message role=tool đi kèm."""
    turns: list[list[Message]] = []
    for m in history:
        if m.get("role") == "system":
            continue
        # kết quả tool ở prompt mode cũng là role=user nhưng không mở turn mới
        if not turns or (m.get("role") == "user" and not is_tool_result(m)):
            turns.append([m])
        else:
            turns[-1].append(m)
    return turns


def _recent_ids(history: list[Message], keep_recent_turns: int,
                keep_recent_tool_results: int | None = None) -> set[int]:
    """id các message được giữ nguyên. Mặc định: mọi message của keep_recent_turns turn cuối.
    keep_recent_tool_results=K: trong các turn đó chỉ bảo vệ K kết quả tool cuối; kết quả tool cũ hơn
    (kể cả trong turn hiện tại) được xử lý như message cũ. User/assistant luôn giữ nên cặp
    assistant(tool_calls)+tool không bị tách — chỉ content của tool result bị thay."""
    turns = split_turns(history)
    recent = [m for t in (turns[-keep_recent_turns:] if keep_recent_turns > 0 else []) for m in t]
    if keep_recent_tool_results is None:
        return {id(m) for m in recent}
    results = [m for m in recent if is_tool_result(m)]
    keep = results[-keep_recent_tool_results:] if keep_recent_tool_results > 0 else []
    return {id(m) for m in recent if not is_tool_result(m)} | {id(m) for m in keep}


def _tool_call_map(history: list[Message]) -> dict[str, tuple[str, str]]:
    return {tc["id"]: (tc.get("function", {}).get("name", "tool"), tc.get("function", {}).get("arguments", ""))
            for m in history if m.get("role") == "assistant" for tc in m.get("tool_calls") or []}


def prune_tool_outputs(history: list[Message], archive: Archive, session_id: str,
                       keep_recent_turns: int = 2, min_tokens: int = 500,
                       keep_recent_tool_results: int | None = None,
                       max_protected_tokens: int | None = None) -> tuple[list[Message], int]:
    """Tầng 1: tool output > min_tokens nằm ngoài keep_recent_turns -> archive + placeholder.
    Output cũ của read_archive không archive lại (đã có trên đĩa) mà thay bằng 1 dòng ghi chú.
    max_protected_tokens: kết quả tool được bảo vệ nhưng lớn hơn mức này vẫn bị archive, chỉ giữ dòng lỗi
    (truncate_output) + placeholder — nếu không, 1 output khổng lồ vừa trả về sẽ được gửi nguyên lên model."""
    recent = _recent_ids(history, keep_recent_turns, keep_recent_tool_results)
    calls = _tool_call_map(history)
    out, pruned = [], 0
    for m in history:
        if not is_tool_result(m):
            out.append(m)
            continue
        prefix, body = _split_prefix(m)
        if m.get("role") == "tool":
            tool, args = calls.get(m.get("tool_call_id"), ("tool", ""))
        else:
            tool, args = (_PROMPT_TOOL_NAME.match(prefix).group(1) if prefix else "tool"), ""
        if id(m) in recent:
            if (max_protected_tokens is not None and tool != "read_archive" and not is_archived(body)
                    and len(body) // 4 > max_protected_tokens):
                entry = archive.save(tool, body, session_id)
                out.append({**m, "content": prefix + truncate_output(body, archive_id=entry.id)
                                            + "\n" + archive.placeholder(entry)})
                pruned += 1
            else:
                out.append(m)
            continue
        if tool == "read_archive" and not body.startswith("[đã đọc") and len(body) // 4 > 100:
            out.append({**m, "content": prefix + f"[đã đọc read_archive({args}): {len(body.splitlines())} dòng"
                                                  " — gọi lại read_archive nếu cần chi tiết]"})
            pruned += 1
            continue
        if is_archived(body) or len(body) // 4 <= min_tokens:
            out.append(m)
            continue
        entry = archive.save(tool, body, session_id)
        out.append({**m, "content": prefix + archive.placeholder(entry)})
        pruned += 1
    return out, pruned


def truncate_output(text: str, max_lines: int = 40, archive_id: str | None = None) -> str:
    """Tầng 2: giữ dòng chứa ERROR/FAIL/Exception/Traceback + vài dòng đầu/cuối.
    archive_id: bản gốc đã lưu -> dòng đánh dấu chỉ đường read_archive để không mất dữ liệu."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    where = f", chỉ giữ dòng ERROR/FAIL — read_archive(\"{archive_id}\")" if archive_id else ""
    head, tail = 5, 5
    budget = max(0, max_lines - head - tail)
    middle = range(head, len(lines) - tail)
    keep = [i for i in middle if _IMPORTANT.search(lines[i])][:budget]
    out = lines[:head]
    last = head - 1
    for i in keep:
        if i > last + 1:
            out.append(f"... ({i - last - 1} dòng lược bớt{where})")
        out.append(lines[i])
        last = i
    tail_start = len(lines) - tail
    if tail_start > last + 1:
        out.append(f"... ({tail_start - last - 1} dòng lược bớt{where})")
    out += lines[tail_start:]
    return "\n".join(out)


def _is_truncated(text: str) -> bool:
    return "dòng lược bớt" in text


def truncate_long_outputs(history: list[Message], archive: Archive, session_id: str, keep_recent_turns: int = 2,
                          max_lines: int = 40, keep_recent_tool_results: int | None = None) -> list[Message]:
    """Áp tầng 2 cho tool output cũ còn dài (chưa archive) — chỉ ngoài phần được bảo vệ.
    Bản gốc được archive trước khi cắt nên vẫn đọc lại được bằng read_archive."""
    recent = _recent_ids(history, keep_recent_turns, keep_recent_tool_results)
    calls = _tool_call_map(history)
    out = []
    for m in history:
        if id(m) not in recent and is_tool_result(m):
            prefix, body = _split_prefix(m)
            if not is_archived(body) and not _is_truncated(body) and len(body.splitlines()) > max_lines:
                if m.get("role") == "tool":
                    tool = calls.get(m.get("tool_call_id"), ("tool", ""))[0]
                else:
                    tool = _PROMPT_TOOL_NAME.match(prefix).group(1) if prefix else "tool"
                entry = archive.save(tool, body, session_id)
                m = {**m, "content": prefix + truncate_output(body, max_lines, archive_id=entry.id)}
        out.append(m)
    return out


# ---------- tầng 3: checkpoint ----------

CHECKPOINT_PROMPT = """Bạn là bộ nén context cho một coding agent. Đọc transcript và tạo CHECKPOINT
để agent làm tiếp công việc mà không cần transcript cũ. Đây là checkpoint công việc, KHÔNG phải tóm tắt chat.

Trả về DUY NHẤT một object JSON đúng schema:
{
  "goal": "mục tiêu tổng thể của user (string, bắt buộc)",
  "current_state": "trạng thái hiện tại: đã làm gì, cái gì còn hỏng (string, bắt buộc)",
  "constraints": ["ràng buộc/yêu cầu bắt buộc user đặt ra"],
  "findings": ["phát hiện đã xác nhận: lỗi, nguyên nhân, test fail, con số"],
  "failed_attempts": ["cách đã thử -> KẾT QUẢ (vì sao không được)"],
  "files": ["tên file liên quan"],
  "next_action": "bước tiếp theo cụ thể (string, bắt buộc)"
}

Quy tắc:
- GIỮ NGUYÊN tên file, mã lỗi, tên test, con số, archive id (a_xxxxxx) như trong transcript.
- KEEP: quyết định thiết kế, lỗi chưa giải quyết, ràng buộc bắt buộc. DROP: log trùng, chi tiết dễ tái tạo.
- Mỗi failed_attempt ghi cả cách thử VÀ kết quả.
- Không bịa thông tin không có trong transcript. Không biết thì ghi ngắn gọn là chưa rõ.
- Nếu có CHECKPOINT CŨ: CẬP NHẬT nó (giữ constraints, failed_attempts, findings cũ còn đúng; thêm mới; sửa
  current_state/next_action), không làm lại từ đầu.
"""


def _render_transcript(history: list[Message], max_chars: int = 2500) -> str:
    parts = []
    for m in history:
        role = m.get("role")
        text = str(m.get("content") or "")
        if role == "system":
            if text.startswith(CHECKPOINT_HEADER):
                continue  # checkpoint cũ được đưa riêng
            text = text[:1500]
        if is_tool_result(m) and not is_archived(text) and len(text) > max_chars:
            text = truncate_output(text, 40)[:max_chars]
        elif len(text) > max_chars:
            text = text[:max_chars] + " …"
        calls = m.get("tool_calls") or []
        if calls:
            text += "\n" + "\n".join(f"-> gọi {tc['function']['name']}({tc['function'].get('arguments', '')})"
                                     for tc in calls)
        label = "tool" if is_tool_result(m) else role
        parts.append(f"### {label}\n{text}")
    return "\n\n".join(parts)


def parse_checkpoint_json(text: str) -> dict[str, Any] | None:
    """Chịu được ```json fence và text thừa trước/sau object."""
    if not text:
        return None
    candidates = re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL) + [text]
    for c in candidates:
        start, end = c.find("{"), c.rfind("}")
        if start < 0 or end <= start:
            continue
        try:
            obj = json.loads(c[start:end + 1])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _missing(d: dict[str, Any] | None) -> list[str]:
    if d is None:
        return list(Checkpoint.REQUIRED)
    return [k for k in Checkpoint.REQUIRED if not str(d.get(k) or "").strip()]


LIST_LIMITS = {"findings": 8, "constraints": 12, "failed_attempts": 12, "files": 15}
ITEM_MAX_CHARS = 300
_ARCHIVE_ID = re.compile(r"a_[0-9a-f]{6}")


def _norm(text: str) -> str:
    """Chuẩn hóa để so trùng: lower, bỏ dấu tiếng Việt, bỏ archive id, bỏ dấu câu, gộp khoảng trắng."""
    t = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = _ARCHIVE_ID.sub(" ", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split())


def _similar(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    return na == nb or difflib.SequenceMatcher(None, na, nb).ratio() > 0.85


def _clip(item: str) -> str:
    item = " ".join(str(item).split())
    return item if len(item) <= ITEM_MAX_CHARS else item[:ITEM_MAX_CHARS - 1] + "…"


def _dedup(items: list[str]) -> list[str]:
    """Bỏ mục rỗng và mục _similar với mục đã giữ (giữ mục xuất hiện trước)."""
    out: list[str] = []
    for x in items:
        x = _clip(x)
        if x and not any(_similar(x, y) for y in out):
            out.append(x)
    return out


def _cap(items: list[str], limit: int, keep_oldest: bool) -> list[str]:
    if len(items) <= limit:
        return items
    if keep_oldest:  # lịch sử (vd failed_attempts): giữ 3 mục đầu + mục mới nhất
        head = min(3, limit)
        return items[:head] + items[len(items) - (limit - head):]
    return items[:limit]


def _merge_lists(old: list[str], new: list[str], field: str = "findings") -> list[str]:
    """Hợp nhất incremental: constraints/failed_attempts giữ thứ tự cũ -> mới (không mất mục cũ);
    findings/files ưu tiên mục mới. Mục gần giống nhau (_similar) chỉ giữ 1."""
    history_like = field in ("constraints", "failed_attempts")
    merged = _dedup(old + new) if history_like else _dedup(new + old)
    return _cap(merged, LIST_LIMITS.get(field, 10), keep_oldest=history_like)


def make_checkpoint(client: LLMClient, history: list[Message], previous: Checkpoint | None = None) -> Checkpoint:
    """Tầng 3: gọi LLM trả JSON đúng schema; thiếu trường REQUIRED -> gọi lại tối đa 2 lần."""
    user = "## TRANSCRIPT\n\n" + _render_transcript(history)
    if previous is not None:
        user = ("## CHECKPOINT CŨ (cập nhật, không bỏ mục còn đúng)\n```json\n"
                + json.dumps(previous.to_dict(), ensure_ascii=False, indent=2) + "\n```\n\n" + user)
    messages: list[Message] = [{"role": "system", "content": CHECKPOINT_PROMPT},
                               {"role": "user", "content": user + "\n\nTrả về JSON checkpoint."}]
    data: dict[str, Any] | None = None
    best: dict[str, Any] | None = None
    for _ in range(3):  # 1 lần + tối đa 2 lần gọi lại
        resp = client.chat(messages, [])
        data = parse_checkpoint_json(resp.content)
        if data is not None and (best is None or len(_missing(data)) < len(_missing(best))):
            best = data
        missing = _missing(data)
        if not missing:
            break
        messages = messages + [
            {"role": "assistant", "content": resp.content or ""},
            {"role": "user", "content": "JSON không hợp lệ hoặc thiếu trường bắt buộc: " + ", ".join(missing)
                                        + ". Trả lại DUY NHẤT object JSON đầy đủ theo schema."}]
    cp = Checkpoint.from_dict(best or {})
    # dedup + giới hạn cả khi không có checkpoint cũ (model hay lặp 1 ý nhiều lần)
    for f in LIST_LIMITS:
        setattr(cp, f, _merge_lists(getattr(previous, f) if previous else [], getattr(cp, f), f))
    cp.goal, cp.current_state, cp.next_action = (_clip(cp.goal), _clip(cp.current_state), _clip(cp.next_action))
    # vẫn thiếu sau 3 lần: lấy từ checkpoint cũ, cuối cùng mới ghi "chưa rõ"
    for k in Checkpoint.REQUIRED:
        if not getattr(cp, k):
            setattr(cp, k, (getattr(previous, k) if previous else "") or "(chưa rõ — xem các turn gần nhất)")
    return cp


# ---------- tầng 4: rebuild ----------

def checkpoint_message(checkpoint: Checkpoint) -> Message:
    return {"role": "system",
            "content": f"{CHECKPOINT_HEADER} (context cũ đã được compact; raw tool output xem bằng read_archive)\n\n"
                       + checkpoint.to_markdown()}


def rebuild(history: list[Message], checkpoint: Checkpoint, keep_recent_turns: int = 2) -> list[Message]:
    """Tầng 4: [system gốc, system 'CHECKPOINT ...', *các turn gần nhất nguyên vẹn]."""
    system = history[0] if history and history[0].get("role") == "system" else None
    turns = split_turns(history)
    recent = turns[-keep_recent_turns:] if keep_recent_turns > 0 else []
    out = ([system] if system else []) + [checkpoint_message(checkpoint)]
    for t in recent:
        out += t
    return out
