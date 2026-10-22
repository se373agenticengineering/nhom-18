# Bài tập tuần 7 — Memory & Context Engineering

Agent Python tự viết loop (không dùng agent framework), chạy với mọi provider OpenAI-compatible
(OpenAI, OpenRouter, Gemini, Anthropic, Groq, Ollama, LM Studio, vLLM). Hai challenge:

- **A — Persistent memory**: nhớ quy ước dự án qua nhiều session, cập nhật khi quy ước đổi.
- **B1 — Compaction**: compact session dài mà agent vẫn nhớ lỗi, cách đã thử, bước tiếp.
- **B2 — Code Mode**: trả lời câu hỏi trên nhiều file log, raw log không vào context (Docker sandbox).

## Chạy thử

Yêu cầu Python ≥ 3.10 (nhóm dùng 3.13).

```bash
py -3.13 -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env      # sửa LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
python -m agent.cli -v    # hoặc: --base-url ... --api-key ... --model ...
python -m pytest -q
```

Model local không hỗ trợ tool calling: đặt `LLM_TOOL_MODE=prompt`.

## Cấu trúc

| Thư mục | Nội dung | Phụ trách |
|---|---|---|
| `agent/` | core loop, LLM client, tool registry, hooks, CLI | Người 1 |
| `memory/` | Challenge A: SQLite store, Markdown view, memory tools, extractor | Người 2 |
| `context/` | Challenge B1: đếm token, pruning, archive, structured checkpoint | Người 3 |
| `codemode/` | Challenge B2: Docker sandbox, tool `run_code`, helper lib | Người 4 |
| `web/` | FastAPI + SSE Web UI | Người 5 |
| `scripts/` | `gen_logs.py`, kịch bản demo | Người 4, 5 |
| `reports/` | báo cáo | Cả nhóm |

## Interface cho các module

Mỗi challenge là một **plugin**: object có một số method sau (xem `agent/hooks.py`):

```python
class MyPlugin:
    def tools(self, registry): ...                      # đăng ký tool
    def on_session_start(self, agent): ...              # vd: nạp MEMORY.md vào system prompt
    def before_llm_call(self, agent, messages): ...     # trả list messages sẽ gửi (không sửa agent.history)
    def after_llm_call(self, agent, response): ...
    def after_tool_call(self, agent, call, result): ... # trả result (có thể rút gọn/archive)
    def on_turn_end(self, agent): ...                   # vd: kiểm tra ngưỡng token -> compact agent.history
    def on_session_end(self, agent): ...                # vd: extractor trích memory

agent = Agent(AgentConfig.from_env(), plugins=[MyPlugin()])
for event in agent.run_iter("..."):   # llm_call | llm_response | tool_call | tool_result | final | error
    ...
```

- `agent.history`: transcript dạng OpenAI messages; plugin compaction được phép thay thế.
- `agent.last_usage` / `agent.usage_total`: `prompt_tokens`, `completion_tokens`, `cached_tokens`, `estimated`.
- `agent.state`: dict để plugin lưu trạng thái riêng.
- Đăng ký tool: `@registry.tool()` trên hàm có type hints + docstring; schema tự sinh.
- Sub-agent: `agent.subagent.as_tool(registry, "delegate", "...", make_agent)` bọc một `Agent` con thành tool.
- `agent.cancel()` dừng loop; `LLM_STREAM=true` phát event `text_delta`; transcript JSONL ở `data/sessions/`.
- `python -m agent.cli --resume <session_id>` chạy tiếp session cũ; Ctrl+C trong CLI dừng câu đang chạy.
