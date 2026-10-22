"""CLI chạy thử agent: python -m agent.cli [--base-url ... --api-key ... --model ...]"""
from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
from typing import Iterator

from .config import AgentConfig
from .factory import Features, build_agent, find_plugin
from .loop import Agent
from .types import Event


def run_cancellable(agent: Agent, user: str) -> Iterator[Event]:
    """Chạy agent ở thread phụ; Ctrl+C lần 1 gọi agent.cancel() và chờ lượt hiện tại dừng, lần 2 thoát hẳn."""
    q: queue.Queue = queue.Queue()
    done = object()

    def worker() -> None:
        try:
            for ev in agent.run_iter(user):
                q.put(ev)
        except Exception as e:  # noqa: BLE001
            q.put(Event("error", {"message": f"{type(e).__name__}: {e}"}))
        finally:
            q.put(done)

    threading.Thread(target=worker, daemon=True).start()
    interrupted = False
    while True:
        try:
            item = q.get(timeout=0.2)
        except queue.Empty:
            continue
        except KeyboardInterrupt:
            if interrupted:
                raise
            interrupted = True
            agent.cancel()
            print("\n  [đang dừng, chờ lượt gọi model/tool hiện tại xong... Ctrl+C lần nữa để thoát]")
            continue
        if item is done:
            return
        yield item


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Agent CLI (bt-tuan7)")
    ap.add_argument("--base-url")
    ap.add_argument("--api-key")
    ap.add_argument("--model")
    ap.add_argument("--tool-mode", choices=["native", "prompt"])
    ap.add_argument("--memory", action="store_true", help="bật Challenge A")
    ap.add_argument("--compaction", action="store_true", help="bật Challenge B1")
    ap.add_argument("--codemode", action="store_true", help="bật Challenge B2")
    ap.add_argument("--resume", metavar="SESSION", help="chạy tiếp session cũ: session_id hoặc đường dẫn .jsonl")
    ap.add_argument("-v", "--verbose", action="store_true", help="in toàn bộ event")
    args = ap.parse_args()

    config = AgentConfig.from_env().with_(base_url=args.base_url, api_key=args.api_key,
                                          model=args.model, tool_mode=args.tool_mode)
    features = Features(memory=args.memory, compaction=args.compaction, codemode=args.codemode)
    agent = build_agent(config, features, resume=args.resume)
    if args.resume:
        print(f"  [resume session {agent.session_id}: {len(agent.history)} message]")
    print(f"session={agent.session_id} model={config.model} url={config.base_url} mode={config.tool_mode} "
          f"tools={agent.registry.names()}\nLệnh: /new (session mới), /compact, /exit; Ctrl+C dừng câu đang chạy")

    while True:
        try:
            user = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user in ("/exit", "/quit"):
            break
        if user == "/new":
            for ev in agent.end_session():
                print(f"  [{ev.type}] {json.dumps(ev.data, ensure_ascii=False, default=str)[:500]}")
            agent = build_agent(config, features)
            print(f"  [session mới {agent.session_id}]")
            continue
        if user == "/compact":
            plugin = find_plugin(agent, "CompactionPlugin")
            if plugin is None:
                print("  [chưa bật --compaction]")
            else:
                r = plugin.compact_now(agent)
                print(f"  [compacted {r.tokens_before} -> {r.tokens_after} tokens]")
            continue
        if not user:
            continue
        streamed = False
        for ev in run_cancellable(agent, user):
            if ev.type == "text_delta":
                print(ev.data["text"], end="", flush=True)
                streamed = True
            elif ev.type == "tool_call":
                print(f"  -> {ev.data['name']}({json.dumps(ev.data['arguments'], ensure_ascii=False)})")
            elif ev.type == "tool_result" and args.verbose:
                print(f"  <- {ev.data['result'][:300]}")
            elif ev.type == "llm_response" and args.verbose:
                print(f"  [usage] {ev.data['usage']}")
            elif ev.type == "final":
                print() if streamed else print(ev.data["content"])
                u = ev.data["usage_total"]
                print(f"  (turns={ev.data['turns']} prompt={u['prompt_tokens']} "
                      f"completion={u['completion_tokens']} cached={u['cached_tokens']})")
            elif ev.type in ("memory_injected", "memory_extracted", "compacted"):
                print(f"  [{ev.type}] {json.dumps(ev.data, ensure_ascii=False, default=str)[:500]}")
            elif ev.type == "cancelled":
                print("  [đã dừng]")
            elif ev.type == "error":
                print(f"  [error] {ev.data['message']}")
    agent.end_session()


if __name__ == "__main__":
    main()
