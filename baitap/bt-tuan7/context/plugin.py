"""CompactionPlugin: cắm Challenge B1 vào Agent.

    plugin = CompactionPlugin()
    agent = Agent(cfg, plugins=[plugin])
    plugin.compact_now(agent)   # /compact thủ công (CLI, nút Web UI)
"""
from __future__ import annotations

from dataclasses import asdict

from agent.tools import ToolRegistry
from agent.types import ToolCall

from .archive import Archive
from .compactor import (Checkpoint, CompactReport, check_tool_pairs, count_tokens, is_archived, is_tool_result,
                        make_checkpoint, prune_tool_outputs, rebuild, split_turns, truncate_long_outputs,
                        truncate_output)

_SKIP_ARCHIVE_TOOLS = ("read_archive", "checkpoint")  # không archive lại chính output đọc từ archive


class CompactionPlugin:
    def __init__(self, archive: Archive | None = None, threshold: float = 0.7,
                 tool_output_budget: int = 8000, max_tool_output_tokens: int = 4000,
                 keep_recent_turns: int = 2):
        self.archive = archive
        self.threshold = threshold                    # tỉ lệ agent.config.context_limit
        self.tool_output_budget = tool_output_budget  # tổng token tool output trong history
        self.max_tool_output_tokens = max_tool_output_tokens  # 1 output vượt mức -> truncate ngay
        self.keep_recent_turns = keep_recent_turns
        if self.archive is None:
            self.archive = Archive()
        self._milestone: str | None = None            # note từ tool checkpoint(), xử lý ở on_turn_end

    def tools(self, registry: ToolRegistry) -> None:
        """Đăng ký read_archive(id, start_line=0, max_lines=200) và checkpoint(note) — tool checkpoint
        cho agent tự báo hết milestone, đặt cờ để on_turn_end compact với reason='milestone'."""
        archive = self.archive

        @registry.tool()
        def read_archive(id: str, start_line: int = 0, max_lines: int = 200) -> str:
            """Đọc lại raw tool output đã archive (id dạng a_xxxxxx trong placeholder [archived ...]).
            start_line/max_lines để đọc từng đoạn."""
            try:
                text = archive.load(id, start_line, max_lines)
            except KeyError:
                return f"ERROR: không có archive '{id}'. Dùng đúng id trong placeholder [archived a_xxxxxx ...]."
            return text or f"(hết nội dung: start_line={start_line} vượt quá số dòng)"

        @registry.tool()
        def checkpoint(note: str) -> str:
            """Báo đã xong một milestone (vd: đã tìm ra nguyên nhân). Context sẽ được compact ở cuối lượt này;
            note là tóm tắt ngắn kết quả milestone."""
            self._milestone = note or "(milestone)"
            return "OK: sẽ compact context ở cuối lượt này."

    def after_tool_call(self, agent, call: ToolCall, result: str) -> str:
        """Output > max_tool_output_tokens: archive bản đầy đủ, trả truncate_output + placeholder."""
        if call.name in _SKIP_ARCHIVE_TOOLS or not isinstance(result, str) or is_archived(result):
            return result
        if len(result) // 4 <= self.max_tool_output_tokens:
            return result
        entry = self.archive.save(call.name, result, agent.session_id)
        return truncate_output(result) + "\n" + self.archive.placeholder(entry)

    def _tool_tokens(self, history) -> int:
        return sum(len(str(m.get("content") or "")) // 4 for m in history if is_tool_result(m))

    def on_turn_end(self, agent) -> None:
        """Kiểm tra: count_tokens(history) > threshold*context_limit, tool output > budget, hoặc cờ milestone
        -> self.compact(agent, reason)."""
        # chưa có gì ngoài các turn gần nhất thì compact cũng không giảm được -> bỏ qua
        # (cờ milestone được giữ lại, compact ở lần on_turn_end đầu tiên có turn cũ)
        if len(split_turns(agent.history)) <= self.keep_recent_turns:
            return
        if self._milestone is not None:
            self.compact(agent, "milestone")
            return
        tokens = count_tokens(agent.history)
        last = getattr(agent, "last_usage", None)
        if last is not None and not last.estimated and last.prompt_tokens:
            tokens = max(tokens, last.prompt_tokens)  # số thật của provider nếu có
        if tokens > self.threshold * agent.config.context_limit:
            self.compact(agent, "auto_threshold")
        elif self._tool_tokens(agent.history) > self.tool_output_budget:
            self.compact(agent, "auto_tool_output")

    def compact_now(self, agent) -> CompactReport:
        return self.compact(agent, "manual")

    def compact(self, agent, reason: str) -> CompactReport:
        """prune -> checkpoint (truyền checkpoint trước đó nếu có) -> rebuild -> gán agent.history.
        Lưu agent.state['checkpoint'], thêm vào agent.state['compactions'],
        agent.emit('compacted', {...report, 'checkpoint': checkpoint.to_markdown()})."""
        history = agent.history
        tokens_before = count_tokens(history)
        # tầng 1 + 2
        pruned_history, pruned = prune_tool_outputs(history, self.archive, agent.session_id,
                                                    keep_recent_turns=self.keep_recent_turns)
        pruned_history = truncate_long_outputs(pruned_history, self.keep_recent_turns)
        tokens_pruned = count_tokens(pruned_history)
        # tầng 3
        source = list(pruned_history)
        if self._milestone is not None:
            source.append({"role": "user", "content": f"[milestone] Agent báo xong milestone: {self._milestone}"})
        prev = agent.state.get("checkpoint")
        previous = Checkpoint.from_dict(prev) if isinstance(prev, dict) else prev
        cp = make_checkpoint(agent.client, source, previous)
        # tầng 4
        new_history = rebuild(pruned_history, cp, self.keep_recent_turns)
        errors = check_tool_pairs(new_history)
        if errors:  # không bao giờ được xảy ra; giữ history cũ thay vì gửi history hỏng lên API
            raise RuntimeError("rebuild tạo history không hợp lệ: " + "; ".join(errors))
        agent.history = new_history
        self._milestone = None
        tokens_after = count_tokens(new_history)
        report = CompactReport(reason, tokens_before, tokens_after, pruned, cp)
        data = {"reason": reason, "tokens_before": tokens_before, "tokens_after": tokens_after,
                "pruned": pruned, "checkpoint": cp.to_markdown()}
        agent.state["checkpoint"] = cp.to_dict()
        agent.state.setdefault("compactions", []).append({**data, "tokens_after_prune": tokens_pruned,
                                                          "checkpoint_data": asdict(cp)})
        agent.emit("compacted", data)
        return report
