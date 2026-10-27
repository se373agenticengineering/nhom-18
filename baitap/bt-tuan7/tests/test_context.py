"""Test Challenge B1 (compaction) bằng FakeClient, không gọi API thật."""
import json
import re

from agent import Agent, AgentConfig, LLMResponse, ToolCall, ToolRegistry, Usage
from context.archive import Archive
from context.compactor import (Checkpoint, check_tool_pairs, count_tokens, make_checkpoint, prune_tool_outputs, rebuild,
                               split_turns, truncate_output)
from context.plugin import CompactionPlugin

CP = {"goal": "Fix refresh-token race", "current_state": "test failing",
      "constraints": ["keep API backward compatible"], "findings": ["fail khi refresh đồng thời"],
      "failed_attempts": ["tăng TTL -> không tác dụng"], "files": ["auth.ts"],
      "next_action": "inspect locking around refresh"}


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.seen = []

    def chat(self, messages, tools):
        self.seen.append((list(messages), tools))
        return self.responses.pop(0)


def big_log(n=3000):
    lines = [f"PASS test_case_{i} ({i % 7}ms)" for i in range(n)]
    lines[100] = "FAILED test_refresh_concurrent - AssertionError: expected 200 got 401"
    lines[2000] = "FAILED test_refresh_retry - Error: token reused"
    return "\n".join(lines)


def tool_turn(i, content, mode="native"):
    if mode == "prompt":
        return [{"role": "user", "content": f"câu {i}"},
                {"role": "assistant", "content": '```tool\n{"name": "run_tests", "arguments": {}}\n```'},
                {"role": "user", "content": f"[Kết quả tool run_tests]\n{content}"},
                {"role": "assistant", "content": f"trả lời {i}"}]
    return [{"role": "user", "content": f"câu {i}"},
            {"role": "assistant", "content": None,
             "tool_calls": [{"id": f"c{i}a", "type": "function", "function": {"name": "run_tests", "arguments": "{}"}},
                            {"id": f"c{i}b", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": f"c{i}a", "content": content},
            {"role": "tool", "tool_call_id": f"c{i}b", "content": "ok"},
            {"role": "assistant", "content": f"trả lời {i}"}]


def make_history(n_turns=4, mode="native"):
    h = [{"role": "system", "content": "sys"}]
    for i in range(n_turns):
        h += tool_turn(i, big_log(), mode)
    return h


# 1
def test_split_turns_keeps_tool_pairs():
    for mode in ("native", "prompt"):
        turns = split_turns(make_history(3, mode))
        assert len(turns) == 3
        for t in turns:
            assert t[0]["role"] == "user" and not t[0]["content"].startswith("[Kết quả")
            assert check_tool_pairs(t) == []


# 2
def test_prune_archives_old_outputs_keeps_recent(tmp_path):
    archive = Archive(tmp_path)
    h = make_history(4)
    out, n = prune_tool_outputs(h, archive, "s1", keep_recent_turns=2)
    assert n == 2
    old = [m for m in out[1:11] if m["role"] == "tool" and m["tool_call_id"].endswith("a")]
    assert all(m["content"].startswith("[archived a_") and 'read_archive("' in m["content"] for m in old)
    assert "2 FAILED: FAILED test_refresh_concurrent" in old[0]["content"]
    assert out[11:] == h[11:]  # 2 turn cuối nguyên vẹn
    aid = old[0]["content"].split()[1].rstrip(":")
    assert archive.load(aid, 0, 0) == big_log()
    assert archive.load(aid, 100, 1).startswith("FAILED test_refresh_concurrent")
    assert check_tool_pairs(out) == []


def test_prune_prompt_mode_keeps_prefix(tmp_path):
    out, n = prune_tool_outputs(make_history(3, "prompt"), Archive(tmp_path), "s1")
    assert n == 1
    assert out[3]["content"].startswith("[Kết quả tool run_tests]\n[archived a_")
    assert "run_tests, 3000 dòng" in out[3]["content"]


# 3
def test_truncate_keeps_fail_lines():
    text = truncate_output(big_log(), max_lines=40)
    assert "FAILED test_refresh_concurrent" in text and "FAILED test_refresh_retry" in text
    assert text.startswith("PASS test_case_0") and text.rstrip().endswith("PASS test_case_2999 (3ms)")
    assert len(text.splitlines()) < 40
    assert truncate_output("ngắn") == "ngắn"


# 4
def test_make_checkpoint_retries_and_parses_fence():
    client = FakeClient([
        LLMResponse('{"goal": "x"}'),                                   # thiếu trường
        LLMResponse("không phải json"),                                 # hỏng
        LLMResponse("Đây là kết quả:\n```json\n" + json.dumps(CP, ensure_ascii=False) + "\n```\nHết."),
    ])
    cp = make_checkpoint(client, make_history(1))
    assert len(client.seen) == 3 and all(tools == [] for _, tools in client.seen)
    assert cp.next_action == "inspect locking around refresh"
    assert cp.constraints == ["keep API backward compatible"]
    assert "thiếu trường" in client.seen[1][0][-1]["content"]


def test_make_checkpoint_incremental_keeps_old_attempts():
    prev = Checkpoint.from_dict(CP)
    new = dict(CP, failed_attempts=["retry khi refresh lỗi -> vẫn fail"], current_state="2 cách đã thử")
    client = FakeClient([LLMResponse(json.dumps(new, ensure_ascii=False))])
    cp = make_checkpoint(client, make_history(1), prev)
    assert "CHECKPOINT CŨ" in client.seen[0][0][-1]["content"]
    assert cp.failed_attempts == ["tăng TTL -> không tác dụng", "retry khi refresh lỗi -> vẫn fail"]  # cũ -> mới
    md = cp.to_markdown()
    for key in ("Goal", "Current state", "Constraints", "Findings", "Failed attempts", "Files", "Next action"):
        assert f"**{key}:**" in md


# 5
def make_agent(tmp_path, responses, **plugin_kw):
    reg = ToolRegistry()

    @reg.tool()
    def run_tests() -> str:
        """Chạy test."""
        return big_log()

    client = FakeClient(responses)
    plugin = CompactionPlugin(Archive(tmp_path), **plugin_kw)
    agent = Agent(AgentConfig(context_limit=16000), client=client, registry=reg, plugins=[plugin])
    return agent, plugin, client


def test_plugin_auto_compacts_and_emits(tmp_path):
    agent, plugin, client = make_agent(tmp_path, [LLMResponse(json.dumps(CP))])
    agent.history = make_history(4)  # ~60k token >> 0.7*16000
    plugin.on_turn_end(agent)
    events = list(agent._drain())
    assert [e.type for e in events] == ["compacted"]
    data = events[0].data
    assert {"reason", "tokens_before", "tokens_after", "pruned", "checkpoint"} <= set(data)   # khóa theo quy ước
    # ratio chưa đo = 1.0; calibrated_* = cả request (history + schema tool)
    assert data["estimated"] is True and data["calibrated_before"] == data["tokens_before"] + plugin._schema_est
    assert data["ratio"] == 1.0 and "tokens_after_prune" in data
    assert data["reason"] == "auto_threshold" and data["tokens_before"] > data["tokens_after"]
    # 2 output ở turn cũ + output quá lớn trong 2 turn gần nhất (ngoài 3 vòng tool cuối)
    # + output quá lớn trong 3 vòng được bảo vệ (vượt max_tool_output_tokens vẫn bị archive)
    assert data["pruned"] == 4 and "backward compatible" in data["checkpoint"]
    json.dumps(data)
    assert agent.state["checkpoint"]["goal"] == CP["goal"] and len(agent.state["compactions"]) == 1
    assert agent.history[1]["content"].startswith("## CHECKPOINT")
    assert len(split_turns(agent.history)) == 2


def test_plugin_full_loop_after_tool_call_and_milestone(tmp_path):
    agent, plugin, client = make_agent(tmp_path, [
        LLMResponse("", [ToolCall("t1", "run_tests", {})]),
        LLMResponse("", [ToolCall("t2", "checkpoint", {"note": "đã thấy 2 test fail"})]),
        LLMResponse(json.dumps(CP)),            # lời gọi checkpoint của compactor
        LLMResponse("Xong."),
    ], max_tool_output_tokens=4000, keep_recent_turns=1)
    agent.history = make_history(1)[:1] + [{"role": "user", "content": "chào"}, {"role": "assistant", "content": "hi"}]
    events = list(agent.run_iter("chạy test"))
    tool_results = [e.data["result"] for e in events if e.type == "tool_result"]
    assert "[archived a_" in tool_results[0] and len(tool_results[0]) < 4000
    compacted = [e.data for e in events if e.type == "compacted"]
    assert compacted and compacted[0]["reason"] == "milestone"
    assert "[milestone]" in client.seen[2][0][-1]["content"]
    aid = tool_results[0].split("[archived ")[1].split(":")[0]
    assert plugin.archive.load(aid, 0, 0) == big_log()           # raw đầy đủ trên đĩa
    page = agent.registry.execute("read_archive", {"id": aid, "start_line": 95, "max_lines": 500})
    assert page.splitlines()[5].startswith("FAILED test_refresh_concurrent")
    assert len(page.splitlines()) == 201 and "start_line=295" in page    # tối đa 200 dòng + gợi ý đọc tiếp
    assert agent.registry.execute("read_archive", {"id": "a_ffffff"}).startswith("ERROR")
    assert check_tool_pairs(agent.history) == []


def test_milestone_deferred_until_old_turns(tmp_path):
    agent, plugin, client = make_agent(tmp_path, [LLMResponse(json.dumps(CP))], keep_recent_turns=1)
    agent.history = [{"role": "system", "content": "sys"}] + tool_turn(0, "ok")
    plugin._milestone = "xong bước 1"
    plugin.on_turn_end(agent)               # chỉ 1 turn: không có gì để bỏ -> hoãn
    assert "compactions" not in agent.state and plugin._milestone
    agent.history += tool_turn(9, "ok")
    plugin.on_turn_end(agent)
    assert agent.state["compactions"][-1]["reason"] == "milestone" and plugin._milestone is None


def test_skipped_compact_does_not_block_later_turns(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))] * 2, keep_recent_turns=1)
    agent.history = [{"role": "system", "content": "sys"}] + tool_turn(0, big_log())[:4]   # 1 turn, log mới nhất
    plugin.on_turn_end(agent)
    first = agent.state["compactions"][-1]                      # log mới nhất vẫn quá lớn -> archive + giữ dòng lỗi
    log_msg = next(m for m in agent.history if m.get("role") == "tool" and "[archived a_" in m["content"])
    assert not first.get("skipped") and "FAILED test_refresh_concurrent" in log_msg["content"]
    agent.history += [{"role": "assistant", "content": "xong"}] + tool_turn(1, "ok")
    plugin.on_turn_end(agent)                                   # turn chứa log giờ là turn cũ -> phải compact
    last = agent.state["compactions"][-1]
    assert not last.get("skipped") and last["tokens_after"] < last["tokens_before"] / 5


def test_milestone_ignored_within_2_turns_of_last_compact(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))] * 2, keep_recent_turns=1)
    agent.history = [{"role": "system", "content": "sys"}] + tool_turn(0, "ok") + tool_turn(1, "ok")
    plugin._milestone = "m1"
    plugin.on_turn_end(agent)
    assert len(agent.state["compactions"]) == 1
    agent.history += tool_turn(2, "ok")                         # mới 1 turn sau lần compact
    plugin._milestone = "m2"
    plugin.on_turn_end(agent)
    assert len(agent.state["compactions"]) == 1 and agent.state["milestones_ignored"] == ["m2"]
    agent.history += tool_turn(3, "ok")                         # 2 turn sau -> milestone được xử lý
    plugin._milestone = "m3"
    plugin.on_turn_end(agent)
    assert agent.state["compactions"][-1]["reason"] == "milestone" and len(agent.state["compactions"]) == 2


def test_manual_and_tool_output_trigger(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))] * 2, tool_output_budget=100)
    agent.config = AgentConfig(context_limit=10_000_000)
    agent.history = make_history(3)
    plugin.on_turn_end(agent)
    assert agent.state["compactions"][-1]["reason"] == "auto_tool_output"
    r = plugin.compact_now(agent)
    assert r.reason == "manual" and r.checkpoint.goal == CP["goal"]


def long_turn_history(n_rounds=12):
    """1 câu user, agent tự gọi n_rounds vòng tool (run_tests rồi read_archive lặp lại)."""
    h = [{"role": "system", "content": "sys"}, {"role": "user", "content": "điều tra giúp"}]
    for r in range(n_rounds):
        name = "run_tests" if r % 2 == 0 else "read_archive"
        h += [{"role": "assistant", "content": None,
               "tool_calls": [{"id": f"r{r}", "type": "function",
                               "function": {"name": name, "arguments": '{"id": "a_000000"}'}}]},
              {"role": "tool", "tool_call_id": f"r{r}", "content": big_log(2500)}]
    return h


def test_prune_inside_long_turn_keeps_recent_rounds(tmp_path):
    h = long_turn_history()
    out, n = prune_tool_outputs(h, Archive(tmp_path), "s", keep_recent_turns=2, keep_recent_tool_results=3)
    assert n == 9 and check_tool_pairs(out) == []
    assert out[-6:] == h[-6:]                                   # 3 vòng tool cuối nguyên vẹn
    assert "[archived a_" in out[3]["content"]                  # run_tests cũ -> archive
    assert out[5]["content"].startswith("[đã đọc read_archive(")  # read_archive cũ -> 1 dòng, không archive lại
    assert len(list(tmp_path.glob("s/*.txt"))) == 5
    same, n0 = prune_tool_outputs(h, Archive(tmp_path), "s", keep_recent_turns=2)
    assert n0 == 0 and same == h                                # mặc định: giữ nguyên turn gần nhất như spec


def test_plugin_long_turn_prune_only_and_cooldown(tmp_path):
    agent, plugin, client = make_agent(tmp_path, [LLMResponse(json.dumps(CP))])
    agent.history = make_history(2)[:1] + long_turn_history()[1:]
    agent.state["checkpoint"] = CP                              # đã có checkpoint từ lần compact trước
    before = count_tokens(agent.history)
    plugin.on_turn_end(agent)
    data = agent.state["compactions"][-1]
    # 9 vòng cũ + run_tests quá lớn trong 3 vòng được bảo vệ (read_archive đã bị giới hạn 8000 ký tự)
    assert data["pruned"] == 10 and len(client.seen) == 0      # không gọi LLM
    assert count_tokens(agent.history) < before / 3 and check_tool_pairs(agent.history) == []
    plugin.on_turn_end(agent)                                   # chưa có thêm gì để bỏ -> không compact lại
    assert len(agent.state["compactions"]) == 1


def test_ratio_calibration_used_by_triggers_and_event(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))])
    agent.history = make_history(4)
    est = count_tokens(agent.history)
    plugin.after_llm_call(agent, LLMResponse("", usage=Usage(est * 9, 1, estimated=True)))   # usage ước lượng: bỏ qua
    assert plugin.ratio == 1.0
    schema = plugin._schema_est
    assert schema > 0                                                       # schema tool được tính vào request
    full = est + schema
    plugin.after_llm_call(agent, LLMResponse("", usage=Usage(full * 2, 1)))
    assert abs(plugin.ratio - 1.3) < 1e-9                                  # 0.7*1.0 + 0.3*2.0
    plugin.after_llm_call(agent, LLMResponse("", usage=Usage(full * 2, 1)))
    assert abs(plugin.ratio - 1.51) < 1e-9
    r = plugin.compact_now(agent)
    ev = agent.state["compactions"][-1]
    assert r.tokens_before == est == ev["tokens_before"]                    # tokens_* vẫn là ước lượng
    assert ev["calibrated_before"] == int(full * 1.51)
    assert ev["calibrated_after"] == int((ev["tokens_after"] + schema) * 1.51) and ev["ratio"] == 1.51


def test_threshold_trigger_uses_calibrated_tokens(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))], tool_output_budget=10**9)
    agent.history = [{"role": "system", "content": "sys"}] + [m for i in range(3) for m in tool_turn(i, "x" * 4000)]
    plugin._update_schema_est(agent)
    est = count_tokens(agent.history) + plugin._schema_est                 # cả request: history + schema tool
    agent.config = AgentConfig(context_limit=int(est / 0.7) + 50)          # ước lượng thô: vừa dưới ngưỡng
    plugin.on_turn_end(agent)
    assert "compactions" not in agent.state
    plugin.ratio = 1.5                                                      # đã đo: token thật ~1.5x
    plugin.on_turn_end(agent)
    assert agent.state["compactions"][-1]["reason"] == "auto_threshold"


def test_checkpoint_llm_error_does_not_crash(tmp_path):
    class Down:
        def chat(self, messages, tools):
            raise ConnectionError("Connection error.")

    agent, plugin, _ = make_agent(tmp_path, [])
    agent.client = Down()
    agent.history = make_history(4)
    before = count_tokens(agent.history)
    plugin.on_turn_end(agent)                                   # không raise
    assert "ConnectionError" in agent.state["compaction_errors"][0]
    assert len(split_turns(agent.history)) == 4                 # không bỏ turn khi chưa có checkpoint
    assert count_tokens(agent.history) < before and check_tool_pairs(agent.history) == []
    assert "checkpoint" not in agent.state                      # checkpoint tạm không thành "checkpoint cũ"


def test_compact_single_long_turn_10_pairs(tmp_path):
    out2k = "\n".join(f"line {i} " + "y" * 70 for i in range(100))   # ~2k token mỗi output
    h = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Tiếp tục"}]
    for r in range(10):
        h += [{"role": "assistant", "content": None,
               "tool_calls": [{"id": f"p{r}", "type": "function", "function": {"name": "run_code", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": f"p{r}", "content": out2k}]
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))])
    agent.history = h
    r = plugin.compact(agent, "auto_tool_output")
    assert r.pruned >= 7 and r.tokens_after < r.tokens_before
    assert check_tool_pairs(agent.history) == []
    assert [m["content"] for m in agent.history if m["role"] == "tool"][-3:] == [out2k] * 3


def test_checkpoint_no_growth_no_duplicates_over_3_compactions(tmp_path):
    from context.compactor import _similar
    rounds = [  # model lặp ý cũ với cách viết hơi khác + archive id khác nhau mỗi lần
        dict(CP, findings=["3 FAILED: test_refresh_concurrent (a_111111)", "rotate() không kiểm tra oldToken"],
             failed_attempts=["Tăng TTL 900->3600: không tác dụng"]),
        dict(CP, findings=["3 failed: test_refresh_concurrent (a_222222)", "rotate() KHÔNG kiểm tra oldToken.",
                           "rotate() không kiểm tra oldToken"],
             failed_attempts=["tăng TTL 900 -> 3600 không tác dụng", "Retry khi refresh lỗi: vẫn 401"]),
        dict(CP, findings=["3 FAILED: test_refresh_concurrent (a_333333)", "rotate() không kiểm tra old token"],
             failed_attempts=["retry khi refresh lỗi -> vẫn 401", "Tăng TTL (900->3600) không tác dụng"]),
    ]
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(r, ensure_ascii=False)) for r in rounds])
    lengths = []
    for i in range(3):
        agent.history = make_history(4)
        plugin.compact_now(agent)
        lengths.append(len(agent.state["compactions"][-1]["checkpoint"]))
    cp = Checkpoint.from_dict(agent.state["checkpoint"])
    assert lengths[2] <= lengths[1] + 20                         # không phình qua các lần compact
    for field in ("findings", "failed_attempts", "constraints"):
        items = getattr(cp, field)
        assert not any(_similar(a, b) for i, a in enumerate(items) for b in items[i + 1:]), items
    assert len(cp.findings) == 2 and len(cp.failed_attempts) == 2
    assert any("TTL" in x for x in cp.failed_attempts) and any("etry" in x for x in cp.failed_attempts)
    assert all(len(x) <= 300 for x in cp.findings + cp.failed_attempts)


def test_compact_without_gain_keeps_history(tmp_path):
    agent, plugin, _ = make_agent(tmp_path, [LLMResponse(json.dumps(CP))])
    agent.history = [{"role": "system", "content": "sys"}] + tool_turn(0, "ok") + tool_turn(1, "ok")
    before = list(agent.history)
    plugin.compact_now(agent)                                    # chỉ thêm checkpoint -> token sẽ tăng
    ev = list(agent._drain())[0].data
    assert ev["skipped"] is True and ev["skip_reason"] and ev["tokens_after"] == ev["tokens_before"]
    assert agent.history == before                               # không ghi đè
    assert agent.state["checkpoint"]["goal"] == CP["goal"]       # nhưng vẫn lưu checkpoint


def test_read_archive_pattern_returns_failed_blocks(tmp_path):
    lines = [f"PASS auth.test.ts > case_{i:04d} ({i % 40}ms) debug: request_id=req_{i * 7919:08x}" for i in range(7000)]
    for i in (1733, 4102, 6550):
        lines[i] = f"FAILED auth.test.ts > refresh > test_{i}"
    agent, plugin, _ = make_agent(tmp_path, [])
    aid = plugin.archive.save("run_tests", "\n".join(lines), "s").id
    out = agent.registry.execute("read_archive", {"id": aid, "pattern": "FAILED"})
    assert out.startswith("3 dòng khớp /FAILED/") and len(out) < 2000
    assert out.count("--") == 3 and all(f">  {i}| FAILED" in out for i in (1733, 4102, 6550))
    assert "  1731| PASS" in out and "  1735| PASS" in out                # 2 dòng ngữ cảnh mỗi phía
    assert agent.registry.execute("read_archive", {"id": aid, "pattern": "("}).startswith("ERROR: regex")
    assert 'pattern="FAILED"' in plugin.archive.placeholder(plugin.archive.save("t", "x", "s"))
    big = agent.registry.execute("read_archive", {"id": plugin.archive.save("t", ("z" * 300 + "\n") * 200, "s").id,
                                                  "max_lines": 200})
    assert len(big) < 8200 and "start_line=26" in big                    # cắt 8000 ký tự + gợi ý đọc tiếp


def test_truncate_tier_archives_original(tmp_path):
    from context.compactor import truncate_long_outputs
    body = "\n".join(["ERROR boom at line 50" if i == 50 else f"ok {i}" for i in range(100)])  # 100 dòng, ~200 token
    archive = Archive(tmp_path)
    h = [{"role": "system", "content": "sys"}] + tool_turn(0, body) + tool_turn(1, "ok") + tool_turn(2, "ok")
    out = truncate_long_outputs(h, archive, "s", keep_recent_turns=2)
    text = out[3]["content"]
    aid = re.search(r'read_archive\("(a_[0-9a-f]{6})"\)', text).group(1)
    assert "ERROR boom at line 50" in text and "dòng lược bớt, chỉ giữ dòng ERROR/FAIL — read_archive" in text
    assert archive.load(aid, 0, 0) == body                       # bản gốc không mất
    again = truncate_long_outputs(out, archive, "s", keep_recent_turns=2)
    assert again[3]["content"] == text and len(list(tmp_path.glob("s/*.txt"))) == 1   # không cắt/archive lặp
    assert check_tool_pairs(out) == []


# 6
def test_history_valid_after_compact_any_keep(tmp_path):
    for mode in ("native", "prompt"):
        for keep in (0, 1, 2, 3):
            h = make_history(4, mode)
            out, _ = prune_tool_outputs(h, Archive(tmp_path), "s", keep_recent_turns=keep)
            rebuilt = rebuild(out, Checkpoint.from_dict(CP), keep)
            assert check_tool_pairs(rebuilt) == []
            assert rebuilt[0]["content"] == "sys" and rebuilt[1]["role"] == "system"
            assert len(split_turns(rebuilt)) == min(keep, 4)
            for i, m in enumerate(rebuilt):
                if m["role"] == "tool":
                    prev = next(x for x in reversed(rebuilt[:i]) if x["role"] == "assistant")
                    assert m["tool_call_id"] in {tc["id"] for tc in prev["tool_calls"]}


def test_huge_protected_output_is_archived_before_next_call(tmp_path):
    """1 output khổng lồ vừa trả về (trong K kết quả được bảo vệ) không được gửi nguyên lên model."""
    agent, plugin, client = make_agent(tmp_path, [LLMResponse(json.dumps(CP))], keep_recent_turns=1,
                                       max_tool_output_tokens=10**9)   # after_tool_call không cắt (như demo)
    agent.history = [{"role": "system", "content": "sys"}] + tool_turn(0, big_log())[:4]   # vừa trả kết quả tool, chưa có câu trả lời
    before = count_tokens(agent.history)
    assert before > 0.7 * agent.config.context_limit
    plugin.on_turn_end(agent)
    ev = agent.state["compactions"][-1]
    assert not ev.get("skipped") and ev["pruned"] == 1
    assert count_tokens(agent.history) < 0.7 * agent.config.context_limit
    msg = next(m for m in agent.history if m.get("role") == "tool")
    assert "[archived a_" in msg["content"] and "FAILED test_refresh_concurrent" in msg["content"]
    assert check_tool_pairs(agent.history) == []


def test_small_protected_outputs_untouched(tmp_path):
    h = long_turn_history(4)
    out, n = prune_tool_outputs(h, Archive(tmp_path), "s", keep_recent_turns=1, keep_recent_tool_results=3,
                                max_protected_tokens=10**9)
    assert out[-6:] == h[-6:]                                   # dưới ngưỡng: 3 vòng cuối nguyên vẹn
