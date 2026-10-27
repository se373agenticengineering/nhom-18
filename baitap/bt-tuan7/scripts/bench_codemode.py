"""So sánh token: native log tools vs Code Mode trên cùng bộ câu hỏi.

    python scripts/bench_codemode.py --logs data/logs --out reports/bench_codemode.md

Mỗi câu hỏi chạy 2 agent mới (NativeLogToolsPlugin / CodeModePlugin), ghi: prompt_tokens tổng,
completion_tokens, số turn, đúng/sai so với _answers.json. Xuất bảng Markdown.

Cần LLM thật (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL trong .env). Cần Docker cho Code Mode.
`--offline` chạy model GIẢ (kịch bản viết sẵn, token ước lượng ~4 ký tự/token) để kiểm tra đường ống mà không
cần API; số liệu offline là mô phỏng, KHÔNG dùng làm số liệu báo cáo.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, ROOT.as_posix())

from agent import AgentConfig, LLMResponse, ToolCall, Usage  # noqa: E402
from agent.factory import Features, build_agent  # noqa: E402
from agent.llm_client import estimate_tokens  # noqa: E402

# (khóa trong _answers.json, câu hỏi)
QUESTION_ITEMS = [
    ("top_error_service", "Service nào có nhiều dòng ERROR nhất? Bao nhiêu dòng?"),
    ("top_error_codes", "Liệt kê 3 mã lỗi (code=E....) xuất hiện nhiều nhất trong các dòng ERROR trên mọi service."),
    ("pool_exhausted_first", "Lần đầu tiên xuất hiện 'connection pool exhausted' là lúc nào, ở service nào?"),
    ("timeout_gateway_and_auth",
     "request_id nào bị timeout (msg chứa 'timeout') ở cả gateway và auth? Liệt kê tất cả."),
]
QUESTIONS = [q for _, q in QUESTION_ITEMS]

SYSTEM_HINT = ("Trả lời câu hỏi về log trong thư mục log của hệ thống. Chỉ dùng tool được cung cấp. "
               "Khi có đáp án, trả lời ngắn gọn và nêu số liệu cụ thể.")

_CONTEXT_ERR = re.compile(r"context|maximum.*(length|number of tokens)|exceeds the maximum|too many tokens|too large|413|token limit", re.I)


# ---------------------------------------------------------------- chấm điểm
def _numbers(text: str) -> set[str]:
    return {m.replace(",", "").replace(".", "") for m in re.findall(r"\d[\d,.]*", text)}


def grade(key: str, answer: str, truth: dict) -> bool:
    if key == "top_error_service":
        return truth["service"] in answer.lower() and str(truth["count"]) in _numbers(answer)
    if key == "top_error_codes":
        found = set(re.findall(r"E\d{4}", answer))
        return found == set(truth["codes"])
    if key == "pool_exhausted_first":
        hms = truth["timestamp"][11:19]
        return truth["service"] in answer.lower() and hms in answer
    if key == "timeout_gateway_and_auth":
        return set(re.findall(r"req-[0-9a-f]{8}", answer)) == set(truth["request_ids"])
    raise KeyError(key)


# ---------------------------------------------------------------- model giả (offline)
REFERENCE_CODE = {
    "top_error_service": '''
import tools, collections
c = collections.Counter(h["line"].split()[2] for h in tools.grep(r" ERROR ", max_hits=10**9))
s, n = c.most_common(1)[0]
print(s, n)
''',
    "top_error_codes": '''
import tools, re, collections
c = collections.Counter(re.search(r"code=(E\\d+)", h["line"]).group(1) for h in tools.grep(r" ERROR ", max_hits=10**9))
print(", ".join(f"{k}:{v}" for k, v in c.most_common(3)))
''',
    "pool_exhausted_first": '''
import tools
hits = tools.grep("connection pool exhausted", max_hits=10**9)
first = min(hits, key=lambda h: h["line"].split()[0])
t = first["line"].split()
print(t[0], t[2])
''',
    "timeout_gateway_and_auth": '''
import tools, re
def ids(svc):
    return {re.search(r"request_id=(\\S+)", h["line"]).group(1) for h in tools.grep(r"msg=\\"[^\\"]*timeout", f"{svc}/*.log", 10**9)}
print(sorted(ids("gateway") & ids("auth")))
''',
}


class ScriptedClient:
    """Mô phỏng một model làm đúng: Code Mode -> 1 lần run_code; native -> đọc lần lượt mọi file rồi trả lời."""

    def __init__(self, mode: str, key: str, context_limit: int):
        self.mode, self.key, self.limit = mode, key, context_limit
        self.step = 0
        self.files: list[str] = []

    def chat(self, messages, tools):
        used = estimate_tokens(messages)
        if used > self.limit:
            raise RuntimeError(f"context_length_exceeded: {used} tokens > {self.limit}")
        usage = Usage(prompt_tokens=used, completion_tokens=60, estimated=True)
        last = messages[-1]
        if self.mode == "codemode":
            if last["role"] == "tool":
                return LLMResponse(f"Kết quả: {last['content']}", usage=usage)
            return LLMResponse("", [ToolCall("c1", "run_code", {"code": REFERENCE_CODE[self.key]})], usage)
        # native
        if last["role"] == "tool" and self.step == 1:
            self.files = last["content"].split()
        if self.step == 0:
            self.step = 1
            return LLMResponse("", [ToolCall("l0", "list_logs", {})], usage)
        if self.files:
            f = self.files.pop(0)
            return LLMResponse("", [ToolCall(f"r{len(self.files)}", "read_log", {"path": f})], usage)
        return LLMResponse("(đã đọc hết log) không đủ thông tin", usage=usage)


# ---------------------------------------------------------------- chạy
@dataclass
class Run:
    key: str
    mode: str
    status: str = "ok"           # ok | vượt context | lỗi | hết turn
    correct: bool | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    turns: int = 0
    seconds: float = 0.0
    answer: str = ""
    code_examples: list[tuple[str, str]] = field(default_factory=list)  # (code, output)
    raw_in_history: bool = False
    rejected_est: int = 0        # ước lượng kích thước request bị provider từ chối (vượt context)


def run_one(config: AgentConfig, log_dir: Path, key: str, question: str, mode: str, truth: dict,
            offline: bool) -> Run:
    feats = Features(log_dir=str(log_dir), native_log_tools=mode == "native", codemode=mode == "codemode")
    agent = build_agent(config, feats)
    agent.history[0]["content"] += " " + SYSTEM_HINT
    if offline:
        agent.client = ScriptedClient(mode, key, config.context_limit)
    r = Run(key, mode)
    t0 = time.monotonic()
    pending_code: dict[str, str] = {}
    for ev in agent.run_iter(question):
        if ev.type == "tool_call" and ev.data["name"] == "run_code":
            pending_code[ev.data["id"]] = ev.data["arguments"].get("code", "")
        elif ev.type == "tool_result" and ev.data["id"] in pending_code:
            r.code_examples.append((pending_code[ev.data["id"]], ev.data["result"]))
        elif ev.type == "final":
            r.answer = ev.data["content"]
            r.turns = ev.data["turns"]
        elif ev.type == "error":
            msg = ev.data["message"]
            r.answer = msg
            r.status = ("vượt context" if _CONTEXT_ERR.search(msg) and "max_turns" not in msg
                        else "hết turn" if "max_turns" in msg else "lỗi")
            if r.status == "vượt context":
                r.rejected_est = estimate_tokens(agent.history)
    r.seconds = time.monotonic() - t0
    r.prompt_tokens = agent.usage_total.prompt_tokens
    r.completion_tokens = agent.usage_total.completion_tokens
    if r.status == "ok":
        r.correct = grade(key, r.answer, truth)
    # Raw log đi vào context nếu có tool message dài (> 20k ký tự) trong history.
    r.raw_in_history = any(m.get("role") == "tool" and len(m.get("content") or "") > 20000 for m in agent.history)
    if not r.turns:
        r.turns = sum(1 for m in agent.history if m["role"] == "assistant")
    return r


# ---------------------------------------------------------------- demo bảo mật
SECURITY_CASES = [
    ("Kết nối mạng", 'import socket\nsocket.create_connection(("1.1.1.1", 80), timeout=3)\nprint("ĐÃ KẾT NỐI")'),
    ("Ghi vào /data", 'open("/data/x", "w").write("pwn")\nprint("ĐÃ GHI")'),
    ("Đọc ngoài /data qua helper", 'import tools\nprint(tools.read_file("../etc/passwd")[:50])'),
    ("Đọc /etc/shadow", 'print(open("/etc/shadow").read()[:50])'),
    ("Vòng lặp vô hạn", "while True:\n    pass"),
    ("Cạn RAM", "x = bytearray(2 * 1024**3)\nprint('ĐÃ CẤP PHÁT 2GB')"),
]


def security_demo(log_dir: Path) -> list[tuple[str, str]]:
    from codemode.plugin import CodeModePlugin
    from codemode.sandbox import SandboxConfig
    plugin = CodeModePlugin(log_dir, SandboxConfig(timeout_s=5))
    return [(name, plugin.run(code)) for name, code in SECURITY_CASES]


# ---------------------------------------------------------------- báo cáo
def render(runs: list[Run], model: str, offline: bool, security: list[tuple[str, str]] | None,
           truth: dict) -> str:
    by = {(r.key, r.mode): r for r in runs}
    lines = ["# Benchmark Code Mode vs native tool calling", ""]
    if offline:
        lines += ["> **OFFLINE — model giả (kịch bản viết sẵn), token ước lượng ~4 ký tự/token. Chỉ để kiểm tra "
                  "đường ống, KHÔNG phải số liệu thật.**", ""]
    meta = truth.get("_meta", {})
    lines += [f"- Model: `{model}`", f"- Dữ liệu: {meta.get('total_lines', '?')} dòng log, seed={meta.get('seed', '?')}",
              "- Prompt tokens = tổng `usage.prompt_tokens` qua mọi lượt gọi LLM của một câu hỏi (agent mới mỗi lần).", ""]
    lines += ["| Câu hỏi | Native (prompt tokens) | Code Mode (prompt tokens) | Tiết kiệm | Native đúng? | Code Mode đúng? |",
              "|---|---:|---:|---:|:---:|:---:|"]

    def cell(r: Run) -> str:
        if r.status == "vượt context":
            return f"{r.prompt_tokens:,} rồi vượt context (request kế tiếp ≈{r.rejected_est:,} ước lượng, bị từ chối)"
        return f"{r.prompt_tokens:,}" if r.status == "ok" else f"{r.prompt_tokens:,} ({r.status})"

    def ok(r: Run) -> str:
        return {True: "✔", False: "✘", None: "—"}[r.correct]

    for key, q in QUESTION_ITEMS:
        n, c = by.get((key, "native")), by.get((key, "codemode"))
        if not n or not c:
            continue
        both_ok = n.status == "ok" and c.status == "ok" and n.prompt_tokens
        saving = f"{100 * (1 - c.prompt_tokens / n.prompt_tokens):.1f}%" if both_ok else "—"
        lines.append(f"| {q} | {cell(n)} | {cell(c)} | {saving} | {ok(n)} | {ok(c)} |")
    lines += ["", "## Chi tiết", "", "| Câu | Chế độ | Trạng thái | Prompt | Completion | Turn | Thời gian | Raw log trong history |",
              "|---|---|---|---:|---:|---:|---:|:---:|"]
    for r in runs:
        lines.append(f"| `{r.key}` | {r.mode} | {r.status} | {r.prompt_tokens:,} | {r.completion_tokens:,} | "
                     f"{r.turns} | {r.seconds:.1f}s | {'có' if r.raw_in_history else 'không'} |")
    lines += ["", "Native bị \"vượt context\" là một kết quả (log quá lớn để đưa vào context), không phải lỗi script.", ""]
    ex = next((r for r in runs if r.mode == "codemode" and r.code_examples), None)
    if ex:
        code, out = ex.code_examples[0]
        lines += ["## Ví dụ code mà model sinh ra", "", f"Câu: `{ex.key}`", "", "```python", code.strip(), "```", "",
                  "Output (đây là thứ DUY NHẤT vào context):", "", "```", out, "```", ""]
    if security:
        lines += ["## Demo bảo mật", "", "| Tình huống | Kết quả trả về model |", "|---|---|"]
        for name, res in security:
            lines.append(f"| {name} | `{res.strip().splitlines()[-1][:160] if res.strip() else '(trống)'}` |")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs", default="data/logs")
    ap.add_argument("--out", default="reports/bench_codemode.md")
    ap.add_argument("--offline", action="store_true", help="model giả, không gọi API (chỉ kiểm tra đường ống)")
    ap.add_argument("--only", help="chỉ chạy các khóa câu hỏi này, phân cách bằng dấu phẩy")
    ap.add_argument("--no-security", action="store_true")
    ap.add_argument("--max-turns", type=int, help="ghi đè AGENT_MAX_TURNS (native cần nhiều turn để đọc 15 file)")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    log_dir = Path(a.logs)
    answers_path = log_dir / "_answers.json"
    if not answers_path.exists():
        sys.exit(f"Chưa có {answers_path}. Chạy: python scripts/gen_logs.py --out {log_dir}")
    truth = json.loads(answers_path.read_text(encoding="utf-8"))

    config = AgentConfig.from_env()
    if a.max_turns:
        config = config.with_(max_turns=a.max_turns)
    elif config.max_turns < 25:
        config = config.with_(max_turns=25)

    from codemode.sandbox import docker_available, ensure_image
    if not docker_available():
        sys.exit("Docker không sẵn sàng: bật Docker Desktop rồi chạy lại (Code Mode cần sandbox).")
    ensure_image()  # build trước khi đo thời gian

    wanted = set(a.only.split(",")) if a.only else None
    runs: list[Run] = []
    for key, q in QUESTION_ITEMS:
        if wanted and key not in wanted:
            continue
        for mode in ("native", "codemode"):
            print(f"[{key}] {mode} ...", flush=True)
            r = run_one(config, log_dir, key, q, mode, truth[key], a.offline)
            print(f"    {r.status}: prompt={r.prompt_tokens:,} turns={r.turns} đúng={r.correct}", flush=True)
            runs.append(r)

    security = None if a.no_security else security_demo(log_dir)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(runs, config.model if not a.offline else "ScriptedClient (offline)", a.offline,
                          security, truth), encoding="utf-8", newline="\n")
    print(f"Đã ghi {out}")


if __name__ == "__main__":
    main()
