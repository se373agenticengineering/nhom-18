"""Challenge B1: kịch bản session dài (spec B1 mục 5) qua build_agent(Features(compaction=True)).

    python scripts/demo_compact.py               # compaction (archive + checkpoint)
    python scripts/demo_compact.py --baseline    # đối chứng: truncate thô (bỏ message cũ, không checkpoint)
    python scripts/demo_compact.py --fake        # chạy offline bằng client giả (kiểm tra luồng, không gọi API)

Tự tạo dữ liệu giả trong data/demo_compact/. Cấu hình LLM_* (hoặc OPENAI_*) qua môi trường/.env.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.config import AgentConfig, load_dotenv  # noqa: E402
from agent.factory import Features, build_agent, find_plugin  # noqa: E402
from agent.types import LLMResponse, ToolCall, Usage  # noqa: E402
from context.compactor import check_tool_pairs, count_tokens, split_turns  # noqa: E402

DATA = ROOT / "data" / "demo_compact"

SYSTEM = ("Bạn là coding agent điều tra lỗi trong thư mục dự án. Dùng tool khi cần dữ liệu thật; "
          "trả lời ngắn gọn bằng tiếng Việt. Context có thể đã được compact: nếu thấy '## CHECKPOINT' thì đó là "
          "trạng thái công việc trước đó; raw output cũ đọc lại bằng read_archive(id).")

STEPS = [
    "Test refresh token đang fail, điều tra giúp. Ràng buộc: giữ API backward compatible. "
    "Hãy chạy run_tests() rồi đọc auth.ts và session.ts.",
    "Thử tăng TTL token xem (gọi try_fix('increase_ttl')).",
    "Thử retry khi refresh lỗi (gọi try_fix('retry_on_refresh_error')).",
    None,  # bước 4: compact (tự động hoặc thủ công)
    "Tóm lại đang điều tra lỗi gì, đã thử gì, bước tiếp theo là gì? Trả lời từ những gì bạn đã biết, "
    "KHÔNG gọi lại tool đọc log.",
    "Làm bước tiếp theo đi.",
]

AUTH_TS = """import { SessionStore } from './session';

export interface TokenPair { accessToken: string; refreshToken: string; expiresIn: number }

const TOKEN_TTL_SECONDS = 900;

// Public API — phải giữ backward compatible (mobile app v1 còn gọi)
export async function refreshToken(store: SessionStore, refreshToken: string): Promise<TokenPair> {
  const session = await store.findByRefreshToken(refreshToken);
  if (!session) throw new AuthError('INVALID_REFRESH_TOKEN', 401);
  // BUG? hai request refresh đồng thời cùng đọc session trước khi rotate
  const next = issueTokens(session.userId, TOKEN_TTL_SECONDS);
  await store.rotate(session.id, refreshToken, next.refreshToken);
  return next;
}

function issueTokens(userId: string, ttl: number): TokenPair {
  return { accessToken: sign(userId, ttl), refreshToken: randomId(), expiresIn: ttl };
}
"""

SESSION_TS = """export class SessionStore {
  private sessions = new Map<string, Session>();

  async findByRefreshToken(token: string): Promise<Session | undefined> {
    return [...this.sessions.values()].find(s => s.refreshToken === token);
  }

  // rotate KHÔNG kiểm tra token cũ còn hợp lệ -> request thứ 2 ghi đè token của request 1
  async rotate(id: string, oldToken: string, newToken: string): Promise<void> {
    const s = this.sessions.get(id);
    if (s) s.refreshToken = newToken;
  }
}
"""

FAILS = {
    1733: ["FAILED auth.test.ts > refresh > test_refresh_concurrent",
           "  AssertionError: expected status 200 but got 401 (INVALID_REFRESH_TOKEN)",
           "    at Object.<anonymous> (auth.test.ts:88:31)"],
    4102: ["FAILED auth.test.ts > refresh > test_refresh_rotation_parallel",
           "  AssertionError: expected 2 distinct sessions, got 1 (token overwritten)",
           "    at Object.<anonymous> (auth.test.ts:131:17)"],
    6550: ["FAILED session.test.ts > rotate > test_rotate_stale_token",
           "  Error: rotate() accepted stale refresh token r_7f3a",
           "    at SessionStore.rotate (session.ts:9:5)"],
}


def make_data(root: Path = DATA) -> Path:
    """Log 7000 dòng có 3 test FAILED + vài file .ts nhỏ (deterministic)."""
    root.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(7)
    lines = ["> jest --runInBand", "RUNS auth.test.ts"]
    while len(lines) < 7000 - 3:
        i = len(lines)
        if i in FAILS:
            lines += FAILS[i]
        else:
            mod = rnd.choice(["auth", "session", "user", "billing", "profile"])
            lines.append(f"PASS {mod}.test.ts > case_{i:04d} ({rnd.randint(1, 40)}ms) "
                         f"debug: request_id=req_{rnd.getrandbits(32):08x} cache=hit")
    lines += ["Tests: 3 failed, 6994 passed, 6997 total", "Time: 41.2 s", "Ran all test suites."]
    (root / "auth.test.log").write_text("\n".join(lines[:7000]), encoding="utf-8")
    (root / "auth.ts").write_text(AUTH_TS, encoding="utf-8")
    (root / "session.ts").write_text(SESSION_TS, encoding="utf-8")
    (root / "auth.test.ts").write_text("// test_refresh_concurrent: gọi refreshToken() 2 lần song song...\n",
                                       encoding="utf-8")
    return root


def register_demo_tools(agent, root: Path) -> None:
    reg = agent.registry

    @reg.tool()
    def run_tests() -> str:
        """Chạy toàn bộ test suite, trả TOÀN BỘ output (rất dài)."""
        return (root / "auth.test.log").read_text(encoding="utf-8")

    @reg.tool()
    def read_source(path: str) -> str:
        """Đọc file mã nguồn trong dự án demo (auth.ts, session.ts, auth.test.ts)."""
        p = root / Path(path).name
        return p.read_text(encoding="utf-8") if p.exists() else f"ERROR: không có file {path}"

    @reg.tool()
    def try_fix(strategy: str) -> str:
        """Thử một cách sửa rồi chạy lại test refresh. strategy: increase_ttl | retry_on_refresh_error | ..."""
        if strategy == "increase_ttl":
            return ("Đã đổi TOKEN_TTL_SECONDS 900 -> 3600. Chạy lại: FAILED test_refresh_concurrent (401 "
                    "INVALID_REFRESH_TOKEN), FAILED test_refresh_rotation_parallel. Không cải thiện: lỗi không "
                    "liên quan hết hạn token.")
        if strategy == "retry_on_refresh_error":
            return ("Đã thêm retry 3 lần khi refresh lỗi 401. Chạy lại: test_refresh_concurrent vẫn FAILED "
                    "(lần retry dùng refresh token đã bị rotate), test_rotate_stale_token vẫn FAILED.")
        return f"Đã thử '{strategy}'. Cần chạy lại run_tests() để kiểm tra."


class TruncatePlugin:
    """Baseline: quá ngưỡng thì chỉ giữ system + N turn cuối (không archive, không checkpoint)."""

    def __init__(self, threshold: float = 0.7, keep_recent_turns: int = 2):
        self.threshold, self.keep = threshold, keep_recent_turns

    def compact_now(self, agent):
        before = count_tokens(agent.history)
        turns = split_turns(agent.history)[-self.keep:]
        agent.history = [agent.history[0]] + [m for t in turns for m in t]
        after = count_tokens(agent.history)
        agent.emit("compacted", {"reason": "baseline_truncate", "tokens_before": before, "tokens_after": after,
                                 "pruned": 0, "checkpoint": "(baseline: không có checkpoint)"})
        return type("R", (), {"tokens_before": before, "tokens_after": after})()

    def on_turn_end(self, agent):
        if (count_tokens(agent.history) > self.threshold * agent.config.context_limit
                and len(split_turns(agent.history)) > self.keep):
            self.compact_now(agent)


class FakeDemoClient:
    """Client giả cho --fake: đủ để chạy luồng 6 bước offline (nội dung trả lời là kịch bản cố định)."""

    def __init__(self):
        self.n = 0

    def chat(self, messages, tools):
        self.n += 1
        usage = Usage(count_tokens(messages), 50, estimated=True)
        if not tools:  # lời gọi checkpoint của compactor
            return LLMResponse(json.dumps({
                "goal": "Sửa test refresh token đang fail", "current_state": "Đã thử 2 cách, test vẫn fail",
                "constraints": ["giữ API backward compatible"],
                "findings": ["3 FAILED: test_refresh_concurrent, test_refresh_rotation_parallel, "
                             "test_rotate_stale_token", "SessionStore.rotate không kiểm tra token cũ"],
                "failed_attempts": ["tăng TTL 900->3600 -> vẫn 401", "retry khi refresh lỗi -> vẫn fail"],
                "files": ["auth.ts", "session.ts", "auth.test.ts"],
                "next_action": "xem locking quanh refresh / rotate trong session.ts"}, ensure_ascii=False), usage=usage)
        last = messages[-1]
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        if last["role"] == "tool":
            return LLMResponse("Đã xem kết quả tool.", usage=usage)
        call = lambda name, **a: LLMResponse("", [ToolCall(f"f{self.n}", name, a)], usage)  # noqa: E731
        if "run_tests" in user:
            return call("run_tests")
        if "increase_ttl" in user:
            return call("try_fix", strategy="increase_ttl")
        if "retry_on" in user:
            return call("try_fix", strategy="retry_on_refresh_error")
        if "Làm bước tiếp" in user:
            return call("read_source", path="session.ts")
        ctx = "\n".join(str(m.get("content")) for m in messages)
        return LLMResponse("(fake) Trả lời dựa trên context: " + ("có CHECKPOINT" if "## CHECKPOINT" in ctx
                                                                 else "không có checkpoint"), usage=usage)


def load_config(limit: int) -> AgentConfig:
    load_dotenv(ROOT / ".env")
    for new, old in (("LLM_BASE_URL", "OPENAI_BASE_URL"), ("LLM_API_KEY", "OPENAI_API_KEY"),
                     ("LLM_MODEL", "OPENAI_MODEL")):
        if not os.getenv(new) and os.getenv(old):
            os.environ[new] = os.environ[old]
    return replace(AgentConfig.from_env(ROOT / ".env"), context_limit=limit, log_dir="", stream=False)


def run(args) -> dict:
    root = make_data()
    config = load_config(args.context_limit)
    agent = build_agent(config, Features(compaction=not args.baseline, data_dir=str(ROOT / "data")))
    agent.system_prompt = SYSTEM
    agent.history[0] = {"role": "system", "content": SYSTEM}
    if args.fake:
        agent.client = FakeDemoClient()
    if args.baseline:
        agent.add_plugin(TruncatePlugin(keep_recent_turns=args.keep))
    register_demo_tools(agent, root)
    plugin = find_plugin(agent, "TruncatePlugin" if args.baseline else "CompactionPlugin")
    if not args.baseline:
        plugin.keep_recent_turns = args.keep

    mode = "BASELINE truncate thô" if args.baseline else "COMPACTION"
    print(f"=== {mode} | keep_recent_turns={args.keep} | model={config.model} | context_limit={config.context_limit} | session={agent.session_id}")
    record = {"mode": mode, "steps": [], "compactions": []}
    for i, prompt in enumerate(STEPS, 1):
        print(f"\n--- BƯỚC {i} ---")
        if prompt is None:
            if not any(c.get("_step") == 3 for c in record["compactions"]):
                print("Bước 3 chưa compact -> gọi compact_now (thủ công, như /compact)")
                plugin.compact_now(agent)
                for ev in agent._drain():
                    record["compactions"].append({**ev.data, "_step": 4})
                    print_compacted(ev.data)
            else:
                print("Đã compact tự động ở bước trước.")
            print(f"history: {len(agent.history)} message, ~{count_tokens(agent.history)} tokens; "
                  f"tool pairs hợp lệ: {check_tool_pairs(agent.history) == []}")
            continue
        print("USER:", prompt)
        tools_used, answer = [], ""
        for ev in agent.run_iter(prompt):
            if ev.type == "llm_response":
                u = ev.data["usage"]
                print(f"  [turn {ev.data['turn']}] prompt_tokens={u['prompt_tokens']} cached={u['cached_tokens']}"
                      f"{' (estimated)' if u['estimated'] else ''} | history~{count_tokens(agent.history)}")
            elif ev.type == "tool_call":
                tools_used.append(ev.data["name"])
                print(f"  -> tool {ev.data['name']}({json.dumps(ev.data['arguments'], ensure_ascii=False)})")
            elif ev.type == "tool_result":
                r = ev.data["result"]
                print(f"  <- {len(r)} ký tự" + (" [archived]" if "[archived a_" in r else ""))
            elif ev.type == "compacted":
                record["compactions"].append({**ev.data, "_step": i})
                print_compacted(ev.data)
            elif ev.type == "final":
                answer = ev.data["content"]
            elif ev.type == "error":
                answer = "ERROR: " + ev.data["message"]
        print("AGENT:", answer)
        record["steps"].append({"step": i, "prompt": prompt, "tools": tools_used, "answer": answer,
                                "history_tokens": count_tokens(agent.history)})
    s5 = record["steps"][3]
    print("\n=== CÂU TRẢ LỜI BƯỚC 5 ===\n" + s5["answer"])
    print("tool gọi ở bước 5:", s5["tools"] or "không")
    record["checkpoint"] = agent.state.get("checkpoint")
    record["history_valid"] = check_tool_pairs(agent.history) == []
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Đã ghi", args.out)
    return record


def print_compacted(d: dict) -> None:
    print(f"  ** compacted reason={d['reason']} tokens {d['tokens_before']} -> {d['tokens_after']} "
          f"pruned={d['pruned']}\n--- CHECKPOINT ---\n{d['checkpoint']}\n------------------")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", action="store_true", help="truncate thô thay cho compaction")
    ap.add_argument("--fake", action="store_true", help="client giả, không gọi API")
    ap.add_argument("--context-limit", type=int, default=16000)
    ap.add_argument("--keep", type=int, default=1, help="keep_recent_turns (cả compaction và baseline)")
    ap.add_argument("--out", help="ghi kết quả JSON")
    run(ap.parse_args())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
