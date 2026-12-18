"""Context compaction và session state (slide buổi 7, issue #87).

Hội thoại của agent loop dài dần: mỗi vòng thêm một lượt assistant và các kết quả tool. Module này giữ context
nhỏ mà agent vẫn làm đúng việc, theo từng tầng, rẻ trước:

    1. dedupe  : kết quả tool giống hệt một kết quả sau nó -> bỏ bản cũ (log trùng)
    2. prune   : kết quả tool dài ngoài các lượt gần nhất -> lưu nguyên văn ra file, chỉ để tóm tắt vào context
    3. checkpoint: vẫn quá ngưỡng (hoặc xong một milestone) -> thay phần cũ bằng một bản checkpoint 5 mục
    4. rebuild : [checkpoint, N lượt gần nhất nguyên vẹn]

Code lo phần phải chính xác (mục tiêu, ràng buộc, việc đã xong lấy từ lịch sử tool thật, ghép cặp
assistant/tool); model chỉ được nhờ viết trạng thái hiện tại, việc đang mở và bước tiếp theo, và kết quả của model
luôn bị kiểm trước khi dùng, không đạt thì dùng bản dựng bằng code. Mọi lần compaction ghi một span vào trace.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from opsagent.core.schemas import Message
from opsagent.core.trace import check_run_id, redact

CHECKPOINT_HEADER = "## CHECKPOINT"

# 5 mục của checkpoint (slide buổi 7): mục tiêu · ràng buộc · việc đã xong · trạng thái hiện tại ·
# việc đang mở và bước tiếp theo. Tiêu đề viết tiếng Anh vì gửi cho model.
SECTIONS = ("Goal", "Constraints", "Done", "Current state", "Open items and next step")
NONE_MARK = "(none)"
DUPLICATE_PREFIX = "[duplicate of later result"
MAX_ITEM_CHARS = 160
MAX_LIST_ITEMS = 40


# ---------------------------------------------------------------------------
# Checkpoint 5 mục
# ---------------------------------------------------------------------------


class Checkpoint(BaseModel):
    goal: str = ""
    constraints: list[str] = Field(default_factory=list)
    done: list[str] = Field(default_factory=list)
    current_state: str = ""
    open_items: list[str] = Field(default_factory=list)
    next_step: str = ""

    def to_markdown(self, sequence: int = 1, reason: str = "threshold") -> str:
        def bullets(items: list[str]) -> str:
            return "\n".join(f"- {i}" for i in items) if items else NONE_MARK

        return (
            f"{CHECKPOINT_HEADER} (compaction #{sequence}, reason={reason})\n"
            f"### {SECTIONS[0]}\n{self.goal or NONE_MARK}\n"
            f"### {SECTIONS[1]}\n{bullets(self.constraints)}\n"
            f"### {SECTIONS[2]}\n{bullets(self.done)}\n"
            f"### {SECTIONS[3]}\n{self.current_state or NONE_MARK}\n"
            f"### {SECTIONS[4]}\nOpen:\n{bullets(self.open_items)}\nNext step: {self.next_step or NONE_MARK}\n"
        )


def check_checkpoint(checkpoint: Checkpoint | str) -> list[str]:
    """Kiểm bản checkpoint đủ 5 mục; trả danh sách lỗi, rỗng = hợp lệ.

    Văn bản phải có đủ 5 tiêu đề đúng thứ tự. Mục tiêu, trạng thái hiện tại và bước tiếp theo bắt buộc có nội dung;
    ràng buộc, việc đã xong và việc đang mở được phép rỗng (ghi `(none)`) vì có lúc chưa có gì để ghi.
    """
    if isinstance(checkpoint, str):
        try:
            checkpoint = parse_checkpoint(checkpoint)
        except ValueError as exc:
            return [str(exc)]
    issues = []
    if not checkpoint.goal.strip():
        issues.append("missing section: Goal")
    if not checkpoint.current_state.strip():
        issues.append("missing section: Current state")
    if not checkpoint.next_step.strip():
        issues.append("missing section: Open items and next step (no next step)")
    return issues


def parse_checkpoint(text: str) -> Checkpoint:
    """Đọc lại checkpoint từ văn bản; ném ValueError nếu thiếu tiêu đề hoặc sai thứ tự."""
    if not text.lstrip().startswith(CHECKPOINT_HEADER):
        raise ValueError("not a checkpoint")
    positions = []
    for name in SECTIONS:
        m = re.search(rf"^### {re.escape(name)}\s*$", text, flags=re.MULTILINE)
        if not m:
            raise ValueError(f"missing section: {name}")
        positions.append(m)
    if [m.start() for m in positions] != sorted(m.start() for m in positions):
        raise ValueError("sections out of order")
    bodies = []
    for i, m in enumerate(positions):
        end = positions[i + 1].start() if i + 1 < len(positions) else len(text)
        bodies.append(text[m.end() : end].strip())

    def single(body: str) -> str:
        return "" if body == NONE_MARK else body

    def items(body: str) -> list[str]:
        return [ln[2:].strip() for ln in body.splitlines() if ln.startswith("- ")]

    open_body, _, next_line = bodies[4].partition("Next step:")
    return Checkpoint(
        goal=single(bodies[0]),
        constraints=items(bodies[1]),
        done=items(bodies[2]),
        current_state=single(bodies[3]),
        open_items=items(open_body),
        next_step=single(next_line.strip()),
    )


def is_checkpoint_message(message: Message) -> bool:
    return message.role == "user" and (message.content or "").lstrip().startswith(CHECKPOINT_HEADER)


# ---------------------------------------------------------------------------
# Kho lưu nguyên văn kết quả tool
# ---------------------------------------------------------------------------


class ArchiveEntry(BaseModel):
    archive_id: str
    tool: str
    path: str
    chars: int
    summary: str


class ToolOutputArchive:
    """Lưu kết quả tool ra file `<root>/<run_id>/<archive_id>.txt`; chỉ tóm tắt đi vào context.

    Kết quả là JSON thì các khoá nhạy cảm (`redact` của trace: salary, token, ...) bị che trước khi ghi, nên file
    không còn đúng từng byte với kết quả gốc. Thư mục archive cần quyền đọc như thư mục audit.
    """

    def __init__(self, root: Path | str):
        self.root = Path(root)

    def save(self, run_id: str, tool: str, body: str) -> ArchiveEntry:
        check_run_id(run_id)
        archive_id = "a_" + hashlib.sha1(f"{tool}\n{body}".encode(), usedforsecurity=False).hexdigest()[:8]
        path = self.root / run_id / f"{archive_id}.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(_redact_body(body), encoding="utf-8")
        return ArchiveEntry(
            archive_id=archive_id,
            tool=tool,
            path=str(path),
            chars=len(body),
            summary=summarize_tool_content(body),
        )

    def read(self, run_id: str, archive_id: str) -> str:
        check_run_id(run_id)
        return (self.root / run_id / f"{archive_id}.txt").read_text(encoding="utf-8")


def _redact_body(body: str) -> str:
    """Che khoá nhạy cảm nếu body là JSON; không phải JSON thì giữ nguyên (không có khoá để che)."""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return body
    cleaned = redact(data)
    return body if cleaned == data else json.dumps(cleaned, ensure_ascii=False)


def summarize_tool_content(content: str) -> str:
    """Tóm tắt một kết quả tool (JSON của `ToolResult`) thành một dòng; không phải JSON thì cắt đầu.

    Hiểu cả hai dạng placeholder do compaction tạo ra, để lần compaction sau vẫn đọc được kết quả đã bị thu gọn.
    """
    if content.startswith("[archived "):
        m = re.search(r"\| (status=[^|]*?) \| full output", content)
        return m.group(1) if m else "status=unknown"
    if content.startswith(DUPLICATE_PREFIX):
        return "duplicate"
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return _clip(" ".join(content.split()), 120)
    if not isinstance(data, dict) or "status" not in data:
        return _clip(" ".join(content.split()), 120)
    parts = [f"status={data['status']}"]
    payload = data.get("data")
    if isinstance(payload, list):
        parts.append(f"data=list[{len(payload)}]")
    elif isinstance(payload, dict):
        parts.append("data keys=" + ",".join(list(payload)[:6]))
    elif payload is not None:
        parts.append(f"data={_clip(str(payload), 60)}")
    error = data.get("error")
    if isinstance(error, dict) and error.get("message"):
        parts.append(f"error={_clip(str(error['message']), 80)}")
    elif data.get("hint"):
        parts.append(f"hint={_clip(str(data['hint']), 80)}")
    return "; ".join(parts)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def estimate_tokens(messages: list[Message], chars_per_token: float = 3.0) -> int:
    """Ước lượng thô (ký tự / `chars_per_token`, cộng phần đầu mỗi tin); đủ để so với ngưỡng, không dùng để tính tiền.

    Mặc định 3 ký tự/token (CSKH đang dùng). Tiếng Việt có dấu thường nhiều token hơn nên chat chính dùng 2.
    """
    total = 0
    for m in messages:
        total += 4 + int(len(m.content or "") / chars_per_token)
        total += sum(int(len(json.dumps(c.args, ensure_ascii=False)) / chars_per_token) + 8 for c in m.tool_calls)
    return total


def check_tool_pairs(messages: list[Message]) -> list[str]:
    """Mọi `tool` message phải đứng sau assistant có `tool_calls` trùng id; ngược lại mọi tool_call phải có kết quả."""
    issues: list[str] = []
    open_ids: set[str] = set()
    for i, m in enumerate(messages):
        if m.role == "assistant":
            if open_ids:
                issues.append(f"message {i}: tool_calls {sorted(open_ids)} have no result")
            open_ids = {c.id for c in m.tool_calls}
        elif m.role == "tool":
            if m.tool_call_id not in open_ids:
                issues.append(f"message {i}: tool result {m.tool_call_id!r} has no matching tool_call")
            open_ids.discard(m.tool_call_id or "")
        elif m.role == "user" and open_ids:
            issues.append(f"message {i}: tool_calls {sorted(open_ids)} have no result")
            open_ids = set()
    if open_ids:
        issues.append(f"end: tool_calls {sorted(open_ids)} have no result")
    return issues


# ---------------------------------------------------------------------------
# Compactor
# ---------------------------------------------------------------------------


class _State(Protocol):
    """Phần của `LoopState` (core/loop.py) mà compactor đọc và ghi."""

    run_id: str
    task: str
    constraints: dict[str, Any]
    messages: list[Message]
    observations: list[Any]


class Tracer(Protocol):
    def span(self, **record: Any) -> None: ...


class CheckpointDraft(BaseModel):
    """Phần model được phép viết; mục tiêu, ràng buộc và việc đã xong luôn do code điền từ lịch sử thật."""

    current_state: str = ""
    open_items: list[str] = Field(default_factory=list)
    next_step: str = ""


# (mục tiêu, ràng buộc, checkpoint trước, các lượt cũ cần tóm) -> bản nháp; ném lỗi hoặc trả None thì dùng bản dự phòng
Summarizer = Callable[[str, list[str], Checkpoint | None, list[Message]], CheckpointDraft | None]


class CompactionConfig(BaseModel):
    threshold_tokens: int = 6000  # vượt ngưỡng này thì compaction
    keep_recent_groups: int = 2  # số lượt (assistant + kết quả tool) gần nhất giữ nguyên văn
    prune_min_chars: int = 1200  # kết quả tool dài hơn mức này mới đem lưu ra file
    prune_recent_chars: int = 20_000  # kết quả tool dài hơn mức này thì bị lưu ra file kể cả ở lượt gần nhất
    # Tuỳ chọn thêm (mặc định giữ hành vi cũ). Có `target_tokens` thì compaction nén tới mức này thay vì dừng ngay khi
    # vừa dưới ngưỡng, để sau đó còn chỗ trống và không phải nén lại ở lượt kế tiếp (mất cache).
    target_tokens: int | None = None
    chars_per_token: float = 3.0


class CompactionEvent(BaseModel):
    run_id: str
    sequence: int
    reason: str  # threshold | milestone
    tokens_before: int
    tokens_after: int
    deduped: int = 0
    archived: int = 0
    dropped_messages: int = 0
    checkpointed: bool = False
    used_summarizer: bool = False
    fallback_reason: str | None = None


def split_groups(messages: list[Message]) -> tuple[list[Message], list[list[Message]]]:
    """Tách thành phần đầu (nhiệm vụ, checkpoint cũ) và các lượt; mỗi lượt bắt đầu bằng một tin assistant.

    Tin tool và tin harness theo sau thuộc lượt đó, nên không bao giờ tách `tool_calls` khỏi kết quả của nó.
    """
    head: list[Message] = []
    groups: list[list[Message]] = []
    for m in messages:
        if m.role == "assistant":
            groups.append([m])
        elif groups:
            groups[-1].append(m)
        else:
            head.append(m)
    return head, groups


class ContextCompactor:
    def __init__(
        self,
        archive: ToolOutputArchive,
        config: CompactionConfig | None = None,
        *,
        summarizer: Summarizer | None = None,
        milestone: Callable[[_State], bool] | None = None,
        tracer: Tracer | None = None,
        agent: str = "agent",
    ):
        """
        summarizer: nhờ model viết các mục mềm của checkpoint; không truyền thì dùng bản dựng bằng code.
        milestone: trả True khi vừa xong một mốc việc; compaction chạy thêm khi có tool mới kể từ lần trước.
        """
        self.archive, self.cfg = archive, config or CompactionConfig()
        self.summarizer, self.milestone, self.tracer, self.agent = summarizer, milestone, tracer, agent
        self.events: list[CompactionEvent] = []
        self._seen_observations: dict[str, int] = {}

    # -- điểm vào ------------------------------------------------------------

    def maybe_compact(self, state: _State) -> CompactionEvent | None:
        tokens = self._tokens(state.messages)
        if tokens > self.cfg.threshold_tokens:
            reason = "threshold"
        elif (
            self.milestone is not None
            and len(state.observations) > self._seen_observations.get(state.run_id, 0)
            and self.milestone(state)
        ):
            reason = "milestone"
        else:
            return None
        return self.compact(state, reason)

    def compact(self, state: _State, reason: str = "manual") -> CompactionEvent | None:
        before = self._tokens(state.messages)
        head, groups = split_groups(state.messages)
        keep = max(self.cfg.keep_recent_groups, 0)
        old, recent = (groups[:-keep], groups[-keep:]) if keep else (groups, [])
        self._seen_observations[state.run_id] = len(state.observations)

        event = CompactionEvent(
            run_id=state.run_id, sequence=len(self.events) + 1, reason=reason, tokens_before=before, tokens_after=before
        )
        # Lượt gần nhất giữ nguyên văn, trừ khi một kết quả vượt hẳn ngưỡng: nếu không context không bao giờ xuống được.
        recent = self._prune(
            state.run_id, recent, event, min_chars=max(self.cfg.prune_min_chars, self.cfg.prune_recent_chars)
        )
        if not old and not event.archived:
            return None
        slim = self._prune(state.run_id, self._dedupe(old, event), event)
        pruned_messages = [*head, *[m for g in slim for m in g], *[m for g in recent for m in g]]

        # Có `target_tokens` thì phải xuống tới mức đó mới coi là đủ; không thì chỉ cần dưới ngưỡng như trước.
        goal_tokens = self.cfg.target_tokens or self.cfg.threshold_tokens
        if not old or (reason == "threshold" and self._tokens(pruned_messages) <= goal_tokens):
            state.messages = pruned_messages  # dedupe và prune đã đủ, chưa cần checkpoint
        else:
            state.messages = self._rebuild(state, head, old, slim, recent, event)
            if self.cfg.target_tokens:
                state.messages = self._trim_to_target(state.messages, event)
        event.tokens_after = self._tokens(state.messages)
        self.events.append(event)
        self._trace(state, event)
        return event

    def _tokens(self, messages: list[Message]) -> int:
        return estimate_tokens(messages, self.cfg.chars_per_token)

    def _trim_to_target(self, messages: list[Message], event: CompactionEvent) -> list[Message]:
        """Chỉ khi có `target_tokens`: bỏ các lượt giữ nguyên văn cũ nhất (không tách cặp tool) tới khi đạt mục tiêu."""
        head, groups = split_groups(messages)
        while len(groups) > 1 and self._tokens([*head, *[m for g in groups for m in g]]) > (
            self.cfg.target_tokens or 0
        ):
            event.dropped_messages += len(groups.pop(0))
        return [*head, *[m for g in groups for m in g]]

    # -- tầng 1: dedupe, tầng 2: prune --------------------------------------

    def _dedupe(self, old: list[list[Message]], event: CompactionEvent) -> list[list[Message]]:
        """Giữ bản mới nhất của các kết quả tool giống hệt nhau, bản cũ thành một dòng tham chiếu."""
        last_seen: dict[tuple[str, str], str] = {}
        for g in old:
            for m in g:
                if m.role == "tool":
                    last_seen[(m.name or "", m.content or "")] = m.tool_call_id or ""
        out = []
        for g in old:
            new_g = []
            for m in g:
                key = (m.name or "", m.content or "")
                if m.role == "tool" and last_seen.get(key) != m.tool_call_id and len(key[1]) > 80:
                    m = m.model_copy(update={"content": f"{DUPLICATE_PREFIX} {last_seen[key]}]"})
                    event.deduped += 1
                new_g.append(m)
            out.append(new_g)
        return out

    def _prune(
        self, run_id: str, old: list[list[Message]], event: CompactionEvent, min_chars: int | None = None
    ) -> list[list[Message]]:
        min_chars = self.cfg.prune_min_chars if min_chars is None else min_chars
        out = []
        for g in old:
            new_g = []
            for m in g:
                body = m.content or ""
                if m.role == "tool" and len(body) > min_chars and not body.startswith("[archived "):
                    entry = self.archive.save(run_id, m.name or "tool", body)
                    placeholder = (
                        f"[archived {entry.archive_id}: {entry.tool}, {entry.chars} chars ~{entry.chars // 3} tokens | "
                        f"{entry.summary} | full output: {entry.path}]"
                    )
                    m = m.model_copy(update={"content": placeholder})
                    event.archived += 1
                new_g.append(m)
            out.append(new_g)
        return out

    # -- tầng 3: checkpoint, tầng 4: rebuild ---------------------------------

    def _rebuild(
        self,
        state: _State,
        head: list[Message],
        old: list[list[Message]],
        slim: list[list[Message]],
        recent: list[list[Message]],
        event: CompactionEvent,
    ) -> list[Message]:
        """`old`: các lượt nguyên văn, dựng checkpoint chính xác. `slim`: bản đã dedupe và prune, gửi cho model."""
        prior = next((_try_parse(m.content or "") for m in head if is_checkpoint_message(m)), None)
        goal = prior.goal if prior and prior.goal else state.task
        constraints = _constraint_lines(state.constraints)
        transcript = [m for g in slim for m in g]

        checkpoint = build_checkpoint(goal, constraints, prior, old)  # bản dựng bằng code, luôn dùng được
        if self.summarizer is not None:
            try:
                draft = self.summarizer(goal, constraints, prior, transcript)
                candidate = checkpoint.model_copy(
                    update={
                        "current_state": (draft.current_state if draft else "") or checkpoint.current_state,
                        "open_items": draft.open_items if draft and draft.open_items else checkpoint.open_items,
                        "next_step": (draft.next_step if draft else "") or checkpoint.next_step,
                    }
                )
                issues = check_checkpoint(candidate)
                if draft is None:
                    event.fallback_reason = "summarizer returned nothing"
                elif issues:
                    event.fallback_reason = "; ".join(issues)
                else:
                    checkpoint, event.used_summarizer = candidate, True
            except Exception as exc:
                event.fallback_reason = f"summarizer failed: {type(exc).__name__}: {exc}"

        event.checkpointed = True
        event.dropped_messages = len(transcript) + len([m for m in head if not is_checkpoint_message(m)])
        text = checkpoint.to_markdown(event.sequence, event.reason)
        return [Message(role="user", content=text), *[m for g in recent for m in g]]

    def _trace(self, state: _State, event: CompactionEvent) -> None:
        if self.tracer is None:
            return
        self.tracer.span(
            run_id=state.run_id,
            span_id=uuid.uuid4().hex[:16],
            agent=self.agent,
            kind="node",
            name="context.compact",
            input={"reason": event.reason, "tokens_before": event.tokens_before},
            output=event.model_dump(exclude={"run_id"}),
            duration_ms=0,
        )


def _try_parse(text: str) -> Checkpoint | None:
    try:
        return parse_checkpoint(text)
    except ValueError:
        return None


def _constraint_lines(constraints: dict[str, Any]) -> list[str]:
    return [f"{k}: {json.dumps(v, ensure_ascii=False, default=str)}" for k, v in constraints.items()]


# ---------------------------------------------------------------------------
# Bản checkpoint dựng bằng code
# ---------------------------------------------------------------------------


def build_checkpoint(
    goal: str, constraints: list[str], prior: Checkpoint | None, groups: list[list[Message]]
) -> Checkpoint:
    """Dựng checkpoint từ lịch sử tool thật: việc đã xong là các lời gọi thành công, việc đang mở là lời gọi
    lỗi chưa có lần gọi lại thành công và các câu trả lời bị validator từ chối. Không cần model."""
    done = list(prior.done) if prior else []
    failed: dict[tuple[str, str], str] = {}
    rejected: list[str] = []
    last_state = prior.current_state if prior else ""
    for g in groups:
        calls = {c.id: c for m in g for c in m.tool_calls}
        for m in g:
            if m.role == "assistant" and m.content and not m.tool_calls:
                last_state = f"last assistant message: {_clip(m.content, 120)}"
            elif m.role == "user" and (m.content or "").startswith("[harness]"):
                rejected.append(_clip(m.content or "", MAX_ITEM_CHARS))
            elif m.role == "tool":
                call = calls.get(m.tool_call_id or "")
                args = json.dumps(call.args if call else {}, ensure_ascii=False, sort_keys=True)
                key = (m.name or "tool", args)
                summary = summarize_tool_content(m.content or "")
                if summary == "duplicate":
                    continue  # kết quả giống hệt nằm ở lượt sau, lượt đó sẽ được ghi nhận
                line = _clip(f"{key[0]}({_clip(args, 70)}) -> {summary}", MAX_ITEM_CHARS)
                if summary.startswith(("status=ok", "status=no_data")):
                    if line not in done:
                        done.append(line)
                    failed.pop(key, None)
                else:
                    failed[key] = line
                last_state = f"last tool result: {line}"
    open_items = [f"retry or resolve: {line}" for line in failed.values()] + rejected[-2:]
    if len(done) > MAX_LIST_ITEMS:
        done = [f"({len(done) - MAX_LIST_ITEMS} earlier items omitted)", *done[-MAX_LIST_ITEMS:]]
    next_step = (
        f"Handle the first open item: {open_items[0]}"
        if open_items
        else "Continue from the current state: call the next tool the goal needs, or give the final answer."
    )
    return Checkpoint(
        goal=goal,
        constraints=constraints,
        done=done,
        current_state=last_state or "Task started; no tool results yet.",
        open_items=open_items,
        next_step=next_step,
    )


def llm_summarizer(llm: Any, max_retries: int = 2) -> Summarizer:
    """Summarizer dùng `generate_structured` (tự sửa tối đa 2 lần, #14) với model thật hoặc `FakeLLMClient`."""
    from opsagent.core.structured import generate_structured

    def summarize(
        goal: str, constraints: list[str], prior: Checkpoint | None, transcript: list[Message]
    ) -> CheckpointDraft | None:
        lines = []
        for m in transcript:
            calls = "; ".join(f"{c.name}({json.dumps(c.args, ensure_ascii=False)})" for c in m.tool_calls)
            lines.append(f"{m.role}{f' {m.name}' if m.name else ''}: {_clip(m.content or '', 300)} {calls}".strip())
        prompt = (
            "You maintain a work checkpoint for an agent whose context is being compacted. "
            "Return ONLY a JSON object with keys current_state (string), open_items (list of strings), "
            "next_step (string). Use only facts in the transcript; keep ids, "
            "numbers and tool names exactly. Do not repeat the goal, constraints or the list of finished steps.\n"
            f"Goal: {goal}\nConstraints: {constraints}\n"
            f"Previous checkpoint:\n{prior.to_markdown() if prior else NONE_MARK}\n"
            f"Transcript to summarize:\n" + "\n".join(lines)
        )
        result = generate_structured(llm, [{"role": "user", "content": prompt}], CheckpointDraft, max_retries)
        return result.data if result.is_valid else None

    return summarize
