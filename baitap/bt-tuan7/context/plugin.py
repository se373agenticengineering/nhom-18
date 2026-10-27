"""CompactionPlugin: cắm Challenge B1 vào Agent.

    plugin = CompactionPlugin()
    agent = Agent(cfg, plugins=[plugin])
    plugin.compact_now(agent)   # /compact thủ công (CLI, nút Web UI)
"""
from __future__ import annotations

import json
from dataclasses import asdict

from agent.tools import ToolRegistry
from agent.types import ToolCall

from .archive import Archive
from .compactor import (Checkpoint, CompactReport, check_tool_pairs, count_tokens, is_archived, is_tool_result,
                        make_checkpoint, prune_tool_outputs, rebuild, split_turns, truncate_long_outputs,
                        truncate_output)

_SKIP_ARCHIVE_TOOLS = ("read_archive", "checkpoint")  # không archive lại chính output đọc từ archive
READ_MAX_LINES = 200
READ_MAX_CHARS = 8000


class CompactionPlugin:
    def __init__(self, archive: Archive | None = None, threshold: float = 0.7,
                 tool_output_budget: int = 8000, max_tool_output_tokens: int = 4000,
                 keep_recent_turns: int = 2, keep_recent_tool_results: int = 3,
                 max_protected_tool_tokens: int = 4000):
        self.archive = archive
        self.threshold = threshold                    # tỉ lệ agent.config.context_limit
        self.tool_output_budget = tool_output_budget  # tổng token tool output trong history
        self.max_tool_output_tokens = max_tool_output_tokens  # 1 output vượt mức -> truncate ngay
        self.keep_recent_turns = keep_recent_turns
        if self.archive is None:
            self.archive = Archive()
        self._milestone: str | None = None            # note từ tool checkpoint(), xử lý ở on_turn_end
        # trong các turn gần nhất chỉ bảo vệ K kết quả tool cuối (1 turn có thể kéo hàng chục tool call)
        self.keep_recent_tool_results = keep_recent_tool_results
        # kết quả tool được bảo vệ nhưng lớn hơn mức này vẫn bị archive khi compact (độc lập với
        # max_tool_output_tokens của after_tool_call, vốn có thể bị nâng lên để demo cho log vào history)
        self.max_protected_tool_tokens = max_protected_tool_tokens
        self.min_gain = 0.1                           # compact tự động lần sau phải có thêm >= 10% để bỏ
        self._last_after: int | None = None           # token (ước lượng) ngay sau lần compact trước
        self.ratio = 1.0                              # token thật / ước lượng, cập nhật ở after_llm_call
        self._schema_est = 0                          # ước lượng token của schema tool (gửi kèm mọi request)
        self._user_turns = 0                          # số câu user đã thấy (đếm ở after_llm_call)
        self._last_user_id: int | None = None
        self._compact_turn: int | None = None         # _user_turns tại lần compact gần nhất

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký read_archive(id, start_line=0, max_lines=100, pattern="") và checkpoint(note) — tool checkpoint
        cho agent tự báo hết milestone, đặt cờ để on_turn_end compact với reason='milestone'."""
        archive = self.archive

        @registry.tool()
        def read_archive(id: str, start_line: int = 0, max_lines: int = 100, pattern: str = "") -> str:
            """Đọc lại raw tool output đã archive (id dạng a_xxxxxx trong placeholder [archived ...]).
            Nên dùng pattern (regex, vd "FAILED|Error") để lấy đúng dòng cần kèm 2 dòng ngữ cảnh và số dòng;
            không có pattern thì đọc đoạn start_line..start_line+max_lines (tối đa 200 dòng, 8000 ký tự)."""
            try:
                if pattern:
                    text = archive.grep(id, pattern, context=2, max_matches=50)
                    total = None
                else:
                    n = max(1, min(int(max_lines or 100), READ_MAX_LINES))
                    text = archive.load(id, start_line, n)
                    total = archive.load(id, 0, 0).count("\n") + 1
            except KeyError:
                return f"ERROR: không có archive '{id}'. Dùng đúng id trong placeholder [archived a_xxxxxx ...]."
            except ValueError as e:
                return f"ERROR: {e}"
            text = text.rstrip("\n")
            if not text:
                return f"(hết nội dung: start_line={start_line} vượt quá số dòng)"
            if len(text) > READ_MAX_CHARS:
                text = text[:READ_MAX_CHARS].rsplit("\n", 1)[0]
                if pattern:
                    return text + "\n... (cắt ở 8000 ký tự; dùng pattern hẹp hơn)"
                nxt = int(start_line) + text.count("\n") + 1
                return text + f"\n... (cắt ở 8000 ký tự; đọc tiếp: read_archive(\"{id}\", start_line={nxt}))"
            if total is not None and int(start_line) + n < total:
                nxt = int(start_line) + n
                text += f"\n... (còn đến dòng {total - 1}; đọc tiếp: read_archive(\"{id}\", start_line={nxt}))"
            return text

        @registry.tool()
        def checkpoint(note: str) -> str:
            """CHỈ gọi khi vừa xong một milestone thật (vd: đã xác định nguyên nhân, đã sửa xong và test pass),
            không gọi sau mỗi bước nhỏ hay chỉ để tóm tắt. Context sẽ được compact ở cuối lượt;
            note là kết quả milestone (1–2 câu). Bị bỏ qua nếu vừa compact cách đây chưa đến 2 turn."""
            self._milestone = note or "(milestone)"
            return "OK: sẽ compact context ở cuối lượt này."

    def after_tool_call(self, agent, call: ToolCall, result: str) -> str:
        """Output > max_tool_output_tokens: archive bản đầy đủ, trả truncate_output + placeholder."""
        if call.name in _SKIP_ARCHIVE_TOOLS or not isinstance(result, str) or is_archived(result):
            return result
        if len(result) // 4 <= self.max_tool_output_tokens:
            return result
        entry = self.archive.save(call.name, result, agent.session_id)
        return truncate_output(result, archive_id=entry.id) + "\n" + self.archive.placeholder(entry)

    def _tool_tokens(self, history) -> int:
        return sum(len(str(m.get("content") or "")) // 4 for m in history if is_tool_result(m))

    def _update_schema_est(self, agent) -> None:
        registry = getattr(agent, "registry", None)
        if registry is not None:
            self._schema_est = len(json.dumps(registry.schemas(), ensure_ascii=False)) // 4

    def after_llm_call(self, agent, response) -> None:
        """Hiệu chỉnh ratio = prompt_tokens thật / (count_tokens(history) + schema tool) (làm mượt 0.7/0.3).
        Schema tool gửi kèm mọi request (native: tools, prompt mode: ghép vào system) nhưng không nằm trong
        history; bỏ qua nó thì history nhỏ sẽ bị đánh giá thấp vài lần. Usage ước lượng thì bỏ qua."""
        self._count_user_turn(agent.history)
        self._update_schema_est(agent)
        u = getattr(response, "usage", None)
        est = count_tokens(agent.history) + self._schema_est
        if u is not None and not u.estimated and u.prompt_tokens and est:
            measured = min(4.0, max(0.5, u.prompt_tokens / est))
            self.ratio = 0.7 * self.ratio + 0.3 * measured

    def _real(self, est: int) -> int:
        """Một phần context (vd token tool output) quy ra token thật."""
        return int(est * self.ratio)

    def _real_prompt(self, est_history: int) -> int:
        """Cả request (history + schema tool) quy ra token thật — dùng để so với context_limit."""
        return int((est_history + self._schema_est) * self.ratio)

    def _current_turn_tool_tokens(self, history) -> int:
        turns = split_turns(history)
        return self._tool_tokens(turns[-1]) if turns else 0

    def _count_user_turn(self, history) -> None:
        """Đếm câu user mới (theo identity message, vì history bị thay khi compact nhưng message được giữ)."""
        last = next((m for m in reversed(history) if m.get("role") == "user" and not is_tool_result(m)), None)
        if last is not None and id(last) != self._last_user_id:
            self._last_user_id = id(last)
            self._user_turns += 1

    def on_turn_end(self, agent) -> None:
        """Kiểm tra: count_tokens(history) > threshold*context_limit, tool output > budget, hoặc cờ milestone
        -> self.compact(agent, reason)."""
        self._count_user_turn(agent.history)
        if (self._milestone is not None and self._compact_turn is not None
                and self._user_turns - self._compact_turn < 2):
            # model hay gọi checkpoint() liên tục; vừa compact chưa đến 2 turn thì bỏ qua cờ
            agent.state.setdefault("milestones_ignored", []).append(self._milestone)
            self._milestone = None
        # chưa có turn cũ để bỏ thì compact không giảm được — trừ khi chính turn hiện tại đã quá nhiều tool output
        # (cờ milestone được giữ lại, compact ở lần on_turn_end đầu tiên có thứ để bỏ)
        if (len(split_turns(agent.history)) <= self.keep_recent_turns
                and self._real(self._current_turn_tool_tokens(agent.history)) <= self.tool_output_budget):
            return
        if self._milestone is not None:
            self.compact(agent, "milestone")
            return
        est = count_tokens(agent.history)
        # chỉ còn turn hiện tại, vừa compact mà chưa có thêm >= min_gain để bỏ -> không compact lặp lại;
        # có turn cũ để thay bằng checkpoint thì luôn được compact
        if (self._last_after is not None and est < self._last_after * (1 + self.min_gain)
                and len(split_turns(agent.history)) <= self.keep_recent_turns):
            return
        # mọi trigger so trên token đã hiệu chỉnh: count_tokens * ratio
        self._update_schema_est(agent)
        if self._real_prompt(est) > self.threshold * agent.config.context_limit:
            self.compact(agent, "auto_threshold")
        elif self._real(self._tool_tokens(agent.history)) > self.tool_output_budget:
            self.compact(agent, "auto_tool_output")

    def compact_now(self, agent) -> CompactReport:
        return self.compact(agent, "manual")

    def compact(self, agent, reason: str) -> CompactReport:
        """prune -> checkpoint (truyền checkpoint trước đó nếu có) -> rebuild -> gán agent.history.
        Lưu agent.state['checkpoint'], thêm vào agent.state['compactions'],
        agent.emit('compacted', {...report, 'checkpoint': checkpoint.to_markdown()})."""
        history = agent.history
        tokens_before = count_tokens(history)
        k = self.keep_recent_tool_results
        # tầng 1 + 2
        pruned_history, pruned = prune_tool_outputs(history, self.archive, agent.session_id,
                                                    keep_recent_turns=self.keep_recent_turns,
                                                    keep_recent_tool_results=k,
                                                    max_protected_tokens=self.max_protected_tool_tokens)
        pruned_history = truncate_long_outputs(pruned_history, self.archive, agent.session_id,
                                               self.keep_recent_turns, keep_recent_tool_results=k)
        tokens_pruned = count_tokens(pruned_history)
        prev = agent.state.get("checkpoint")
        previous = Checkpoint.from_dict(prev) if isinstance(prev, dict) else prev
        if (reason not in ("manual", "milestone") and previous is not None
                and len(split_turns(history)) <= self.keep_recent_turns):
            # không còn turn cũ nào để thay bằng checkpoint: tầng 1–2 (không LLM) là đủ, giữ checkpoint cũ
            return self._finish(agent, reason, tokens_before, tokens_pruned, pruned_history, pruned, previous)
        # tầng 3
        source = list(pruned_history)
        if self._milestone is not None:
            source.append({"role": "user", "content": f"[milestone] Agent báo xong milestone: {self._milestone}"})
        try:
            cp = make_checkpoint(agent.client, source, previous)
        except Exception as e:  # noqa: BLE001 — lỗi mạng/provider không được làm sập lượt chat
            agent.state.setdefault("compaction_errors", []).append(f"{type(e).__name__}: {e}")
            # không có checkpoint thì không được bỏ turn cũ; chỉ giữ kết quả tầng 1–2
            cp = previous or Checkpoint(goal="(chưa tạo được checkpoint: lỗi gọi LLM)",
                                        current_state="(xem các turn trong history)",
                                        next_action="(xem các turn trong history)")
            return self._finish(agent, reason, tokens_before, tokens_pruned, pruned_history, pruned, cp,
                                save_checkpoint=previous is not None)
        # tầng 4
        new_history = rebuild(pruned_history, cp, self.keep_recent_turns)
        return self._finish(agent, reason, tokens_before, tokens_pruned, new_history, pruned, cp)

    def _finish(self, agent, reason, tokens_before, tokens_pruned, new_history, pruned, cp,
                save_checkpoint: bool = True) -> CompactReport:
        errors = check_tool_pairs(new_history)
        if errors:  # không bao giờ được xảy ra; giữ history cũ thay vì gửi history hỏng lên API
            raise RuntimeError("compact tạo history không hợp lệ: " + "; ".join(errors))
        self._milestone = None
        self._count_user_turn(agent.history)
        self._compact_turn = self._user_turns
        tokens_after = count_tokens(new_history)
        skipped = tokens_after >= tokens_before
        if skipped:
            # compact không giảm được (vd chỉ thêm checkpoint) -> giữ history cũ, vẫn lưu checkpoint
            tokens_after = tokens_before
        else:
            agent.history = new_history
        self._last_after = tokens_after
        report = CompactReport(reason, tokens_before, tokens_after, pruned, cp)
        # tokens_before/after là ước lượng (~4 ký tự/token); calibrated_* nhân ratio đo từ provider
        data = {"reason": reason, "tokens_before": tokens_before, "tokens_after": tokens_after,
                "pruned": pruned if not skipped else 0, "checkpoint": cp.to_markdown(), "estimated": True,
                "calibrated_before": self._real_prompt(tokens_before),
                "calibrated_after": self._real_prompt(tokens_after),
                "tokens_after_prune": tokens_pruned, "ratio": round(self.ratio, 3)}
        if skipped:
            data.update(skipped=True, skip_reason="compact không giảm token (không có gì đủ lớn để prune/bỏ); "
                                                  "giữ nguyên history")
        if save_checkpoint:  # checkpoint tạm khi gọi LLM lỗi không được làm "checkpoint cũ" cho lần sau
            agent.state["checkpoint"] = cp.to_dict()
        agent.state.setdefault("compactions", []).append({**data, "checkpoint_data": asdict(cp)})
        agent.emit("compacted", data)
        return report
