# 00 — Quy ước chung (mọi người đọc trước)

## Bối cảnh

Bài tập tuần 7 (slide *Memory, Context Engineering & Prompt Caching*). Nhóm làm **Challenge A** (persistent
memory) và **Challenge B** (B1 compaction, B2 Code Mode). Yêu cầu chung: agent có đủ **agent calling, tool, loop**.

Core đã xong ở `agent/`. Loop tự viết, không dùng agent framework, chạy với mọi provider OpenAI-compatible.
Mỗi challenge là một **plugin** cắm vào core qua hooks. Hạn nộp: **28/10**.

## Phân công và nhánh

| Spec | Người | Thư mục được sửa | Nhánh |
|---|---|---|---|
| [A-memory.md](A-memory.md) | Người 2 | `memory/`, `tests/test_memory*.py` | `baitap/bt-tuan7-memory` |
| [B1-compact.md](B1-compact.md) | Người 3 | `context/`, `tests/test_context*.py` | `baitap/bt-tuan7-compact` |
| [B2-codemode.md](B2-codemode.md) | Người 4 | `codemode/`, `scripts/gen_logs.py`, `scripts/bench_codemode.py`, `tests/test_codemode*.py` | `baitap/bt-tuan7-codemode` |
| [UI-demo-baocao.md](UI-demo-baocao.md) | Người 5 | `web/`, `scripts/demo_*.py`, `reports/`, `README.md` | `baitap/bt-tuan7-web` |
| Core | Người 1 | `agent/`, `tests/test_loop.py` | `baitap/bt-tuan7-core` |

**Chỉ sửa thư mục của mình.** Cần đổi `agent/` (thêm hook, sửa interface) thì nhắn Người 1 hoặc mở PR riêng
có ghi rõ lý do. Không đổi chữ ký hàm trong stub khi chưa báo cả nhóm, vì Web UI và script demo dựa vào đó.

## Quy trình git

```bash
git checkout baitap/main && git pull
git checkout -b baitap/bt-tuan7-<phần>
# ... code, commit nhỏ, message dạng: "memory: add SQLite store with supersede"
git push -u origin baitap/bt-tuan7-<phần>
gh pr create --base baitap/main --title "bt-tuan7: <phần>" --body "..."
```

- PR vào **`baitap/main`** (không phải `main`). Cần 1 người review trước khi merge.
- Trước khi mở PR: `python -m pytest -q` pass toàn bộ, không commit `.env`, `data/`, `.venv/`.
- PR body ghi: làm gì, cách test, ảnh/log demo, phần còn thiếu.
- Rebase/merge `baitap/main` mới nhất trước khi xin review.

## Môi trường

```bash
cd baitap/bt-tuan7
py -3.13 -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env     # LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
python -m pytest -q
python -m agent.cli -v                      # core
python -m agent.cli -v --memory --compaction # bật plugin (khi đã cài đặt)
python -m agent.cli --resume <session_id>    # chạy tiếp session cũ trong data/sessions/
# trong CLI: /new = kết thúc session (chạy on_session_end) và mở session mới, /compact, /exit
# Ctrl+C = dừng câu đang chạy (lần 2 thoát hẳn)
```

## Interface core cần biết

| Thứ | Ở đâu | Ghi chú |
|---|---|---|
| `Agent` | `agent/loop.py` | `run(text)`, `run_iter(text)` (yield `Event`), `end_session()` (trả list event), `emit(type, data)`, `cancel()` (gọi từ thread khác) |
| `agent.history` | | list message format OpenAI. Plugin compaction được thay cả list. `history[0]` là system. |
| `agent.state` | | dict tự do cho plugin, đặt khóa có tiền tố rõ ràng (`memory_*`, `checkpoint`, `compactions`) |
| `agent.last_usage`, `agent.usage_total` | `agent/types.py` | `prompt_tokens`, `completion_tokens`, `cached_tokens`, `estimated` |
| `agent.client` | `agent/llm_client.py` | `client.chat(messages, tools=[]) -> LLMResponse`; dùng lại cho extractor/checkpoint |
| `ToolRegistry` | `agent/tools.py` | `@registry.tool()` trên hàm có type hints + docstring; trả `str` hoặc object JSON được |
| Hooks | `agent/hooks.py` | `tools`, `on_session_start`, `before_llm_call`, `after_llm_call`, `after_tool_call`, `on_turn_end`, `on_session_end` |
| `build_agent` | `agent/factory.py` | Lắp agent với `Features(memory=, compaction=, codemode=, native_log_tools=)` |
| `estimate_tokens` | `agent/llm_client.py` | ước lượng ~4 ký tự/token |
| `as_tool` | `agent/subagent.py` | bọc một Agent con thành tool `name(task)`; chỉ câu trả lời cuối về cha |
| Transcript | `agent/transcript.py` | `AGENT_LOG_DIR` (mặc định `data/sessions`) → `<session_id>.jsonl`; `read_transcript(path)` để đọc lại |
| Resume | `agent.resume(path)`, `build_agent(..., resume=id)` | nạp lại history (snapshot mới nhất, kể cả sau compact) để chạy tiếp; CLI `--resume <session_id>` |
| Cấu hình thêm | `.env` | `LLM_TIMEOUT`, `LLM_MAX_RETRIES` (SDK tự retry 429/5xx), `LLM_STREAM`, `AGENT_PARALLEL_TOOLS` |

Quy tắc cho plugin:
- `before_llm_call` trả list messages **sẽ gửi**; không sửa `agent.history` trong hook này.
- Tool **không raise** khi lỗi do input: trả chuỗi `ERROR: ...` để model tự sửa. Registry đã bắt exception, nhưng nên tự trả thông báo rõ ràng.
- Event cho Web UI phát qua `agent.emit(type, data)`; `data` phải JSON-serializable.
- Nhiều tool_calls trong một lượt chạy **song song** (thread): tool phải thread-safe, không dùng chung
  connection SQLite giữa các thread (mở connection trong hàm, hoặc `check_same_thread=False` + lock).
- `after_tool_call` vẫn chạy tuần tự trên thread chính, theo đúng thứ tự tool_calls.

## Danh sách event (Web UI dựa vào)

| type | Ai phát | data |
|---|---|---|
| `llm_call` | core | `turn, n_messages, n_tools` |
| `llm_response` | core | `turn, content, tool_calls, usage` |
| `tool_call` / `tool_result` | core | `id, name, arguments` / `id, name, result` |
| `final` / `error` | core | `content, turns, usage_total` / `message` |
| `text_delta` | core (khi `LLM_STREAM=true`) | `text` — đoạn text đang stream; không ghi vào transcript |
| `cancelled` | core | `turn` — sau `agent.cancel()`; tool chưa chạy nhận kết quả `CANCELLED: ...` |
| `memory_injected` | A | `text` |
| `memory_extracted` | A | `ops` |
| `compacted` | B1 | `reason, tokens_before, tokens_after, pruned, checkpoint` (Markdown) |

## Test

- Unit test dùng `FakeClient` (xem `tests/test_loop.py`), **không gọi API thật** trong pytest.
- Test cần Docker: đánh dấu `@pytest.mark.skipif(not docker_available(), ...)`.
- Dữ liệu tạm dùng fixture `tmp_path` của pytest, không ghi vào `data/` thật.

## Mốc chung

| Ngày | Mốc |
|---|---|
| 22/10 | `gen_logs.py` chạy được (Người 4) — B1 và demo cần |
| 24/10 | Mỗi phần chạy được qua CLI/script + unit test, mở PR |
| 25/10 | Merge, ghép vào Web UI, test 1 provider cloud + 1 local |
| 26/10 | Chạy kịch bản demo, chụp số liệu |
| 27/10 | Báo cáo + README; 28/10 nộp |

## Dùng AI để code

Mỗi spec có mục **Prompt cho AI** ở cuối: copy nguyên khối vào Claude Code / Cursor / Copilot Chat
đang mở ở thư mục `baitap/bt-tuan7`. Đọc lại code AI viết trước khi commit; bạn chịu trách nhiệm phần mình.
