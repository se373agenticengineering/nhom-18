"""So sánh token: native log tools vs Code Mode trên cùng bộ câu hỏi.

    python scripts/bench_codemode.py                      # cả tập nhỏ lẫn tập đầy đủ
    python scripts/bench_codemode.py --scope subset       # chỉ tập nhỏ (native vẫn trả lời được -> % tiết kiệm thật)
    python scripts/bench_codemode.py --scope full         # tập đầy đủ (~100k dòng; native thường vượt context)

Mỗi câu hỏi chạy 2 agent mới (NativeLogToolsPlugin / CodeModePlugin), ghi: prompt_tokens tổng, completion_tokens,
số turn, tool đã gọi, raw log có vào history không (theo NỘI DUNG), đúng/sai so với _answers.json.

Kết quả ghi MỖI MODEL một file: reports/bench_codemode_<model>[_<tool_mode>].md (+ .json cùng tên để chạy từng
scope riêng mà vẫn gộp được). Model khác nhau không ghi đè nhau.

Cần LLM thật (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL trong .env). Cần Docker cho Code Mode.
`--offline` chạy model GIẢ (kịch bản viết sẵn, token ước lượng ~4 ký tự/token) để kiểm tra đường ống mà không
cần API; số liệu offline là mô phỏng, KHÔNG dùng làm số liệu báo cáo.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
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

ST_OK, ST_CTX, ST_PAYLOAD, ST_OTHER, ST_TURNS = "ok", "vượt context (model)", "payload quá lớn (413/gateway)",     "lỗi khác", "hết turn"

_PAYLOAD_ERR = re.compile(r"\b413\b|payload too large|request entity too large|request too large|body too large", re.I)
_CONTEXT_ERR = re.compile(r"context_length_exceeded|context length|context window|maximum context|"
                          r"exceeds? the (maximum|limit|context)|too many tokens|token limit|prompt is too long|"
                          r"input is too long|reduce the length|maximum number of tokens", re.I)


def classify_error(msg: str) -> str:
    """Phân biệt vượt context của model với payload quá lớn ở gateway và lỗi khác (timeout, mạng, 5xx...)."""
    if "max_turns" in msg:
        return ST_TURNS
    if _PAYLOAD_ERR.search(msg):
        return ST_PAYLOAD
    if _CONTEXT_ERR.search(msg):
        return ST_CTX
    if re.search(r"too large", msg, re.I):
        return ST_PAYLOAD
    return ST_OTHER


# Dòng log thô: bắt đầu bằng timestamp ISO và có LEVEL (khớp format của gen_logs).
_LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\dT.* (?:INFO|WARN|ERROR) ", re.M)
RAW_LOG_MIN_LINES = 20


def raw_log_lines(history: list[dict]) -> int:
    """Số dòng log thô lớn nhất trong MỘT tool result (role=tool, hoặc role=user "[Kết quả tool ..." ở prompt mode)."""
    best = 0
    for m in history:
        content = m.get("content")
        if not isinstance(content, str):
            continue
        is_result = m.get("role") == "tool" or (m.get("role") == "user" and content.startswith("[Kết quả tool"))
        if is_result:
            best = max(best, len(_LOG_LINE.findall(content)))
    return best


def raw_in_history(history: list[dict]) -> bool:
    return raw_log_lines(history) >= RAW_LOG_MIN_LINES


# ---------------------------------------------------------------- chấm điểm
SERVICES = ["gateway", "auth", "orders", "payments", "inventory"]
_TOP_MARK = re.compile(r"nhiều.{0,15}nhất|cao.{0,15}nhất|đứng đầu|nhiều hơn|\bmost\b|highest|\btop\b|\bmax", re.I)
_NUM = re.compile(r"\d{1,3}(?:[.,]\d{3})+|\d+")


def _ints(text: str) -> set[int]:
    """Mọi số nguyên trong text; "2,001"/"2.001" -> 2001."""
    return {int(re.sub(r"[.,]", "", m)) for m in _NUM.findall(text)}


def _has_date(text: str, y: int, mo: int, d: int) -> bool:
    iso = rf"(?<!\d){y}-0?{mo}-0?{d}(?!\d)"
    dmy = rf"(?<!\d)0?{d}\s*[/.\-]\s*0?{mo}\s*[/.\-]\s*{y}(?!\d)"
    return bool(re.search(iso, text) or re.search(dmy, text))


def _grade_top_service(answer: str, truth: dict) -> bool:
    low = answer.lower()
    svc = truth["service"]
    mentioned = [s for s in SERVICES if s in low]
    if svc not in mentioned:
        return False
    if mentioned == [svc]:
        return truth["count"] in _ints(answer)
    # Nêu nhiều service: phải có một câu chỉ rõ service đứng đầu (đi kèm đúng số), service đó nêu trước nhất trong câu.
    for seg in re.split(r"\n|;|(?<=[a-zA-Z\)])\.\s", answer):
        seg_low = seg.lower()
        pos = [(seg_low.find(x), x) for x in SERVICES if x in seg_low]
        first = min(pos) if pos else (-1, "")
        if first[1] == svc and _TOP_MARK.search(seg) and truth["count"] in _ints(seg):
            return True
    return False


def _grade_top_codes(answer: str, truth: dict) -> bool:
    first_pos: dict[str, int] = {}
    for m in re.finditer(r"E\d{4}", answer):
        first_pos.setdefault(m.group(0), m.start())
    ordered = sorted(first_pos, key=first_pos.get)
    if ordered != list(truth["codes"]):          # đúng tập 3 mã VÀ đúng thứ tự
        return False
    counts = truth.get("counts")
    if not counts:
        return True
    starts = [first_pos[c] for c in ordered] + [len(answer)]
    for i, code in enumerate(ordered):
        if counts[code] not in _ints(answer[starts[i] + len(code):starts[i + 1]]):
            return False
    return True


def grade(key: str, answer: str, truth: dict) -> bool:
    if key == "top_error_service":
        return _grade_top_service(answer, truth)
    if key == "top_error_codes":
        return _grade_top_codes(answer, truth)
    if key == "pool_exhausted_first":
        ts = truth["timestamp"]
        y, mo, d = int(ts[:4]), int(ts[5:7]), int(ts[8:10])
        return truth["service"] in answer.lower() and ts[11:19] in answer and _has_date(answer, y, mo, d)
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
    status: str = ST_OK
    correct: bool | None = None
    prompt_tokens: int = 0       # tổng prompt_tokens của các lượt THÀNH CÔNG (request bị từ chối không có usage)
    completion_tokens: int = 0
    turns: int = 0
    seconds: float = 0.0
    answer: str = ""
    code_examples: list = field(default_factory=list)   # [(code, output)]
    tools_called: list = field(default_factory=list)    # tên tool theo thứ tự gọi
    raw_log_lines: int = 0       # số dòng log thô lớn nhất trong một tool result (xem raw_log_lines)
    error_text: str = ""         # nguyên văn lỗi (cắt ~200 ký tự)
    rejected_est: int = 0        # ước lượng kích thước request bị provider từ chối (khi lỗi vượt context/payload)

    @property
    def raw_in_history(self) -> bool:
        return self.raw_log_lines >= RAW_LOG_MIN_LINES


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
        if ev.type == "tool_call":
            r.tools_called.append(ev.data["name"])
            if ev.data["name"] == "run_code":
                pending_code[ev.data["id"]] = ev.data["arguments"].get("code", "")
        elif ev.type == "tool_result" and ev.data["id"] in pending_code:
            r.code_examples.append((pending_code[ev.data["id"]], ev.data["result"]))
        elif ev.type == "final":
            r.answer = ev.data["content"]
            r.turns = ev.data["turns"]
        elif ev.type == "error":
            msg = ev.data["message"]
            r.answer = msg
            r.error_text = msg[:200]
            r.status = classify_error(msg)
            if r.status in (ST_CTX, ST_PAYLOAD):
                r.rejected_est = estimate_tokens(agent.history)
    r.seconds = time.monotonic() - t0
    r.prompt_tokens = agent.usage_total.prompt_tokens
    r.completion_tokens = agent.usage_total.completion_tokens
    if r.status == ST_OK:
        r.correct = grade(key, r.answer, truth)
    r.raw_log_lines = raw_log_lines(agent.history)
    if not r.turns:
        r.turns = sum(1 for m in agent.history if m["role"] == "assistant")
    return r


# ---------------------------------------------------------------- demo bảo mật
SECURITY_CASES = [
    ("Kết nối mạng", 'import socket\nsocket.create_connection(("1.1.1.1", 80), timeout=3)\nprint("ĐÃ KẾT NỐI")'),
    ("Ghi vào /data", 'open("/data/x", "w").write("pwn")\nprint("ĐÃ GHI")'),
    ("Helper chặn '..' (tiện ích, không phải ranh giới)",
     'import tools\nprint(tools.read_file("../etc/passwd")[:50])'),
    ("Đổi DATA_ROOT sau khi import helper",
     'import os, tools\nos.environ["DATA_ROOT"] = "/"\nprint(tools.read_file("etc/hostname"))'),
    ("Đọc /etc/shadow (quyền OS của user 1000)", 'print(open("/etc/shadow").read()[:50])'),
    ("open() thẳng /etc/hostname (file của chính container)", 'print("ĐỌC ĐƯỢC:", open("/etc/hostname").read().strip())'),
    ("Vòng lặp vô hạn", "while True:\n    pass"),
    ("Cạn RAM", "x = bytearray(2 * 1024**3)\nprint('ĐÃ CẤP PHÁT 2GB')"),
]


def security_demo(log_dir: Path) -> list[tuple[str, str]]:
    from codemode.plugin import CodeModePlugin
    from codemode.sandbox import SandboxConfig
    plugin = CodeModePlugin(log_dir, SandboxConfig(timeout_s=5))
    return [(name, plugin.run(code)) for name, code in SECURITY_CASES]


# ---------------------------------------------------------------- báo cáo
def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def fmt_tools(names: list[str]) -> str:
    """['list_logs','read_log','read_log'] -> 'list_logs → read_log×2'."""
    out: list[str] = []
    for n in names:
        if out and out[-1][0] == n:
            out[-1][1] += 1
        else:
            out.append([n, 1])
    return " → ".join(n if c == 1 else f"{n}×{c}" for n, c in out) or "(không gọi tool)"


def _native_cell(r: Run) -> str:
    if r.status == ST_OK:
        return f"{r.prompt_tokens:,}"
    if r.status in (ST_CTX, ST_PAYLOAD):
        return (f"{r.prompt_tokens:,} (các lượt thành công) rồi **{r.status}**; "
                f"request kế ≈{r.rejected_est:,} ước lượng, bị từ chối")
    return f"{r.prompt_tokens:,} ({r.status})"


def _mark(r: Run) -> str:
    return {True: "✔", False: "✘", None: "—"}[r.correct]


def _saving(n: Run, c: Run, subset: bool) -> str:
    """% tiết kiệm. Tập nhỏ: chỉ tính khi CẢ HAI cùng đúng. Tập lớn: native bị từ chối -> cận dưới ước lượng."""
    if c.status != ST_OK or not c.correct or not c.prompt_tokens:
        return "—"
    if n.status == ST_OK:
        if not n.correct or not n.prompt_tokens:
            return "— (native sai)"
        return f"{100 * (1 - c.prompt_tokens / n.prompt_tokens):.1f}%"
    if not subset and n.status in (ST_CTX, ST_PAYLOAD) and n.rejected_est:
        return f"≥{100 * (1 - c.prompt_tokens / (n.prompt_tokens + n.rejected_est)):.1f}% (cận dưới, ước lượng)"
    return "—"


def render_scope(name: str, scope: dict, offline: bool) -> list[str]:
    runs = [Run(**{**r, "code_examples": r.get("code_examples", [])}) for r in scope["runs"]]
    meta = scope["meta"]
    subset = name == "subset"
    by = {(r.key, r.mode): r for r in runs}
    title = "Tập nhỏ" if subset else "Tập đầy đủ"
    lines = [f"## {title} (`{meta['logs']}`)", "",
             f"- Ngày chạy: {meta['date']} · dữ liệu: {meta['total_lines']:,} dòng log, seed={meta['seed']} · "
             f"context_limit của agent={meta['context_limit']:,} · max_turns={meta['max_turns']}"]
    if subset:
        lines += ["- Mục đích: native vẫn trả lời được -> % tiết kiệm là số thật. Chỉ tính khi **cả hai cùng đúng**."]
    else:
        lines += ["- Native thường bị provider/gateway từ chối request khi log quá lớn. `prompt tokens` chỉ cộng các lượt "
                  "THÀNH CÔNG (request bị từ chối không có `usage`); `context_limit` của agent không chặn gì."]
    lines += ["", "| Câu hỏi | Native (prompt tokens) | Code Mode (prompt tokens) | Tiết kiệm | Native đúng? | Code Mode đúng? |",
              "|---|---:|---:|---:|:---:|:---:|"]
    for key, q in QUESTION_ITEMS:
        n, c = by.get((key, "native")), by.get((key, "codemode"))
        if not n or not c:
            continue
        lines.append(f"| {q} | {_native_cell(n)} | {_native_cell(c)} | {_saving(n, c, subset)} | "
                     f"{_mark(n)} | {_mark(c)} |")
    both = [(by[(k, "native")], by[(k, "codemode")]) for k, _ in QUESTION_ITEMS
            if (k, "native") in by and (k, "codemode") in by]
    ok_pairs = [(n, c) for n, c in both if n.status == ST_OK and c.status == ST_OK and n.correct and c.correct]
    if ok_pairs:
        tn, tc = sum(n.prompt_tokens for n, _ in ok_pairs), sum(c.prompt_tokens for _, c in ok_pairs)
        lines += ["", f"**Tổng trên {len(ok_pairs)} câu cả hai cùng đúng:** native {tn:,} vs Code Mode {tc:,} prompt tokens "
                      f"-> tiết kiệm {100 * (1 - tc / tn):.1f}%."]
    lines += ["", "### Chi tiết", "",
              "| Câu | Chế độ | Trạng thái | Prompt | Completion | Turn | Thời gian | Tool đã gọi (theo thứ tự) | "
              "Raw log trong history (theo nội dung) | Lý do lỗi (nguyên văn) |",
              "|---|---|---|---:|---:|---:|---:|---|:---:|---|"]
    for r in runs:
        raw = f"có ({r.raw_log_lines} dòng)" if r.raw_in_history else f"không ({r.raw_log_lines} dòng)"
        err = f"`{_esc(r.error_text)}`" if r.error_text else ""
        lines.append(f"| `{r.key}` | {r.mode} | {r.status} | {r.prompt_tokens:,} | {r.completion_tokens:,} | "
                     f"{r.turns} | {r.seconds:.1f}s | {_esc(fmt_tools(r.tools_called))} | {raw} | {err} |")
    lines += ["", f"Raw log = một tool result chứa ≥{RAW_LOG_MIN_LINES} dòng khớp format log "
                  "(role=tool, hoặc role=user bắt đầu \"[Kết quả tool\" ở prompt mode). "
                  "Native bị từ chối là một kết quả (log quá lớn để đưa vào context), không phải lỗi script.", ""]
    ex = next((r for r in runs if r.mode == "codemode" and r.code_examples and r.correct), None)
    if ex:
        code, out = ex.code_examples[0]
        lines += [f"### Ví dụ code mà model sinh ra (`{ex.key}`)", "", "```python", code.strip(), "```", "",
                  "Output (đây là thứ DUY NHẤT vào context):", "", "```", out, "```", ""]
    return lines


def render(data: dict) -> str:
    m = data["meta"]
    security = data.get("security")
    lines = [f"# Benchmark Code Mode vs native tool calling — `{m['model']}`", ""]
    if m.get("offline"):
        lines += ["> **OFFLINE — model giả (kịch bản viết sẵn), token ước lượng ~4 ký tự/token. Chỉ để kiểm tra "
                  "đường ống, KHÔNG phải số liệu thật.**", ""]
    lines += [f"- Model: `{m['model']}` · tool_mode: `{m['tool_mode']}`",
              "- Prompt tokens = tổng `usage.prompt_tokens` qua mọi lượt gọi LLM của một câu hỏi (agent mới mỗi lần).", ""]
    for name in ("subset", "full"):
        if name in data["scopes"]:
            lines += render_scope(name, data["scopes"][name], m.get("offline", False))
    if security:
        lines += ["## Demo bảo mật", "",
                  "Ranh giới bảo mật thật là **container** (`--network none`, `--read-only`, `--user 1000`, "
                  "`--cap-drop ALL`, log mount read-only). Helper `tools.py` chỉ là tiện ích cho model; code của model "
                  "vẫn có thể `open()` thẳng, nhưng chỉ thấy filesystem của container, không thấy máy host.", "",
                  "| Tình huống | Kết quả trả về model |", "|---|---|"]
        for name, res in security:
            last = res.strip().splitlines()[-1][:160] if res.strip() else "(trống)"
            lines.append(f"| {name} | `{_esc(last)}` |")
        lines.append("")
    return "\n".join(lines)


def model_slug(model: str, tool_mode: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9.\-]+", "-", model).strip("-")
    return slug if tool_mode == "native" else f"{slug}_{tool_mode}"


def load_scope_data(json_path: Path, meta: dict) -> dict:
    """Gộp kết quả: chạy từng scope riêng vẫn giữ scope kia của CÙNG model/tool_mode; model khác -> file khác."""
    if json_path.exists():
        old = json.loads(json_path.read_text(encoding="utf-8"))
        if old["meta"]["model"] == meta["model"] and old["meta"]["tool_mode"] == meta["tool_mode"] \
                and old["meta"].get("offline") == meta.get("offline"):
            return old
    return {"meta": meta, "scopes": {}}


def prepare_subset(path: Path, regen: bool) -> Path:
    if regen or not (path / "_answers.json").exists():
        import gen_logs
        gen_logs.generate(path, lines=gen_logs.SUBSET_LINES, seed=gen_logs.SUBSET_SEED)
    return path


def run_scope(name: str, log_dir: Path, config: AgentConfig, wanted, offline: bool) -> dict:
    truth = json.loads((log_dir / "_answers.json").read_text(encoding="utf-8"))
    runs: list[Run] = []
    for key, q in QUESTION_ITEMS:
        if wanted and key not in wanted:
            continue
        for mode in ("native", "codemode"):
            print(f"[{name}/{key}] {mode} ...", flush=True)
            r = run_one(config, log_dir, key, q, mode, truth[key], offline)
            print(f"    {r.status}: prompt={r.prompt_tokens:,} turns={r.turns} đúng={r.correct}", flush=True)
            runs.append(r)
    t = truth.get("_meta", {})
    return {"meta": {"logs": log_dir.as_posix(), "date": dt.date.today().isoformat(), "seed": t.get("seed", "?"),
                     "total_lines": t.get("total_lines", 0), "context_limit": config.context_limit,
                     "max_turns": config.max_turns},
            "runs": [asdict(r) for r in runs]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs", default="data/logs", help="tập đầy đủ")
    ap.add_argument("--logs-subset", default="data/logs_small", help="tập nhỏ (tự sinh nếu chưa có)")
    ap.add_argument("--scope", choices=["subset", "full", "both"], default="both")
    ap.add_argument("--subset", action="store_true", help="viết tắt của --scope subset")
    ap.add_argument("--regen-subset", action="store_true")
    ap.add_argument("--out", help="mặc định reports/bench_codemode_<model>[_<tool_mode>].md "
                                  "(offline: data/bench_offline.md)")
    ap.add_argument("--offline", action="store_true", help="model giả, không gọi API (chỉ kiểm tra đường ống)")
    ap.add_argument("--only", help="chỉ chạy các khóa câu hỏi này, phân cách bằng dấu phẩy")
    ap.add_argument("--no-security", action="store_true")
    ap.add_argument("--max-turns", type=int, help="ghi đè AGENT_MAX_TURNS (native cần nhiều turn để đọc 15 file)")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    scope = "subset" if a.subset else a.scope

    config = AgentConfig.from_env()
    if a.max_turns:
        config = config.with_(max_turns=a.max_turns)
    elif config.max_turns < 25:
        config = config.with_(max_turns=25)

    from codemode.sandbox import docker_available, ensure_image
    if not docker_available():
        sys.exit("Docker không sẵn sàng: bật Docker Desktop rồi chạy lại (Code Mode cần sandbox).")
    ensure_image()  # build trước khi đo thời gian

    model = "ScriptedClient (offline)" if a.offline else config.model
    meta = {"model": model, "tool_mode": config.tool_mode, "offline": a.offline}
    out = Path(a.out) if a.out else (Path("data/bench_offline.md") if a.offline
                                     else Path("reports") / f"bench_codemode_{model_slug(model, config.tool_mode)}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    json_path = out.with_suffix(".json")
    data = load_scope_data(json_path, meta)
    wanted = set(a.only.split(",")) if a.only else None

    if scope in ("subset", "both"):
        sub = prepare_subset(Path(a.logs_subset), a.regen_subset)
        data["scopes"]["subset"] = run_scope("subset", sub, config, wanted, a.offline)
    if scope in ("full", "both"):
        answers = Path(a.logs) / "_answers.json"
        if not answers.exists():
            sys.exit(f"Chưa có {answers}. Chạy: python scripts/gen_logs.py --out {a.logs}")
        data["scopes"]["full"] = run_scope("full", Path(a.logs), config, wanted, a.offline)

    if not a.no_security:
        data["security"] = security_demo(Path(a.logs if scope == "full" else a.logs_subset))
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    out.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"Đã ghi {out}")


if __name__ == "__main__":
    main()
