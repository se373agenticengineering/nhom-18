# Bài tập tuần 7 — Memory & Context Engineering

Agent Python tự viết loop gọi model → tool → kết quả → model. Nhánh Web dựa trên `baitap/main` commit `e921d6a` (đã merge plugin memory Người 2), phát triển trên `baitap/bt-tuan7-web`.

Phần nộp Người 5 cho Challenge A: [báo cáo và nghiệm thu](reports/phan-A-nguoi-5.md). Backend/UI dùng plugin memory thật; không triển khai lại logic memory. B1/B2 vẫn là phạm vi tích hợp sau.

## Cài đặt và kiểm thử

Từ `baitap/bt-tuan7`, Python >= 3.10 (nhóm dùng 3.13):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pytest -q
```

Bộ test không gọi API thật, dùng database tạm. Xem thêm `tests/test_web.py` để kiểm tra session, SSE, lock 409, che key và luồng Web qua MemoryPlugin/MemoryStore thật.

## Chạy Web với Gemini

Core hỗ trợ endpoint OpenAI-compatible. Đã kiểm tra phần A với `gemini-3.1-flash-lite`, tool mode `prompt`. [Tài liệu Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai/) mô tả endpoint và API key.

```powershell
$env:LLM_BASE_URL='https://generativelanguage.googleapis.com/v1beta/openai/'
$env:LLM_MODEL='gemini-3.1-flash-lite'
$env:LLM_TOOL_MODE='prompt'
$env:LLM_MAX_RETRIES='3'
$env:AGENT_PARALLEL_TOOLS='false'
$geminiSecret = Read-Host 'Gemini API key' -AsSecureString
$env:LLM_API_KEY = [System.Net.NetworkCredential]::new('', $geminiSecret).Password
python -m uvicorn web.app:app --host 127.0.0.1 --port 8000
```

Mở `http://127.0.0.1:8000`, chọn **Prompt** ở Tool mode, bật **Memory · A** và tạo session. Để trống URL/key/model trong form để dùng cấu hình server. Với provider khác, thay URL/model và chọn native/prompt phù hợp. Có thể cấu hình qua `.env` theo `.env.example`; không đưa credential vào source hoặc báo cáo.

Gemini prompt mode được lớp `web/provider.py` gộp system prompt, memory và schema tool thành một system message trước khi gửi. Native Gemini mới yêu cầu thought signature mà core hiện chưa bảo toàn; dùng prompt mode cho kịch bản đã nghiệm thu. Web tắt transcript của core dù `AGENT_LOG_DIR` được cấu hình, giữ session trong RAM. Memory và Markdown vẫn được plugin lưu theo thiết kế.

## Demo A trên giao diện

1. Bật Memory, session 1 chốt PostgreSQL/TypeScript/REST/snake_case/prefix `/v1`/JWT. Mở Tool calls, xem `memory_write` và kết quả.
2. Kết thúc, tạo session 2 vẫn bật Memory; hỏi endpoint lấy danh sách user và schema. Tab Memory hiển thị context đã inject sau tin nhắn đầu tiên; kiểm tra code theo quy ước.
3. Kết thúc, session 3 đổi auth sang session cookie để dễ revoke. Kiểm tra JWT superseded (mờ), cookie active; mở **Nguồn / lịch sử** xem lý do, nguồn, thời điểm và ID thay thế.
4. Kết thúc, session 4 hỏi middleware đăng nhập; kiểm tra injected cookie, rồi hỏi auth trước đây và lý do đổi.

Bảng memory tự cập nhật sau chat/kết thúc và khi mở tab. Context đã inject là ảnh chụp lúc mở session, khác với kho dùng chung đã cập nhật sau đó. Nội dung model/tool hiển thị như văn bản; lỗi tool và lỗi đọc memory có trạng thái rõ ràng. Token bar dùng `last_usage.prompt_tokens / context_limit`, biểu đồ theo từng lần gọi model; `estimated` phân biệt usage ước lượng.

## Demo trực tiếp theo nhiệm vụ Người 2

Không cần chạy Web server; dùng cùng cấu hình `LLM_*` ở trên:

```powershell
python scripts/demo_memory.py --db data/demo_memory.db --reset --out reports/demo_output/memory-direct
python scripts/demo_all.py --only memory --memory-db data/demo_memory.db --reset-memory --out reports/demo_output/a-direct-runner --timeout 1800
```

`--reset` chỉ xóa database được chỉ định, không xóa kho mặc định `data/memory.db`. Bỏ cờ này để giữ các bản ghi cũ. Script tạo 4 Agent cho 4 session, chạy 5 bước (câu hỏi lịch sử cùng session 4), in injected/tool calls/kết quả/bảng memory và lưu JSON/summary. Markdown sinh cạnh database trong `<db_stem>_md/`. `demo_all.py --only memory` hiện chạy script thật thay vì skipped; chế độ mặc định toàn bộ vẫn có thể skipped B1/B2 nếu chưa bàn giao.

## Demo qua Web API và thu log

Server ở trên phải đang chạy. Nên chạy demo trên database riêng: mở server từ một thư mục tạm và đặt `PYTHONPATH` trỏ tới `baitap/bt-tuan7`; plugin dùng `data/` tương đối với thư mục server. Script không tự xóa memory hiện có.

```powershell
python scripts/demo_web_memory.py --url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --out reports/demo_output/a-rerun
python scripts/demo_all.py --only memory --web-url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --timeout 1800 --out reports/demo_output/a-runner
```

`demo_web_memory.py` là phần ghép Người 5: gọi API/SSE thật, mỗi session mới một Agent qua backend; lưu event, state, bảng memory, end events và summary. Script độc lập `demo_memory.py` theo nhiệm vụ Người 2 đã được bổ sung; hai đường chạy dùng cùng kịch bản và tiêu chí kiểm tra. Script kiểm tra tool/injection/store; cần đọc câu trả lời để đánh giá đúng endpoint/middleware. Exit 0 khi kiểm tra cấu trúc đạt, exit 1 khi không đạt hoặc lỗi chạy.

Không có `--web-url`, `demo_all.py` giữ hành vi chạy các script Người 2/3/4 khi đã có; exit 2 nếu còn thiếu/stub, exit 1 nếu lỗi/timeout. Không coi skipped là kết quả thực nghiệm.

## CLI, API và cấu trúc

```powershell
python -m agent.cli -v --memory
```

CLI `/new`, `/compact`, `/exit` theo core. Web API: `POST /api/sessions`, `POST /api/sessions/{id}/chat` (SSE), `/end`, `/compact`; `GET /api/sessions/{id}/state`, `/api/memory`. Khi cùng session đang bận, thao tác cạnh tranh trả 409. Không có đăng nhập; chỉ chạy server ở localhost cho demo. Restart làm mất session RAM, không mất database memory.

| Thư mục | Trách nhiệm |
|---|---|
| `agent/` | Core loop, config/client, registry/hooks, CLI — Người 1 |
| `memory/` | SQLite/Markdown/tools/extractor — Người 2, lấy nguyên từ upstream |
| `context/`, `codemode/` | Plugin B1/B2 — Người 3/4 |
| `web/` | Backend/UI, Gemini transport adapter, browser test/driver — Người 5 |
| `scripts/demo_memory.py` | Demo trực tiếp Người 2, bổ sung theo yêu cầu nộp chung |
| `scripts/demo_web_memory.py`, `demo_all.py` | Ghép demo Web A / demo tổng hợp — Người 5 |
| `tests/test_web.py` | Web/API integration tests — Người 5 |
| `reports/` | Báo cáo, ảnh, event/state/usage demo và checklist |

Báo cáo chung: [bao-cao.md](reports/bao-cao.md). Phạm vi nhiệm vụ: [UI-demo-baocao.md](docs/tasks/UI-demo-baocao.md).

Bản nộp đã bổ sung và chạy thành công `scripts/demo_memory.py` qua runner trực tiếp (Gemini thật, 5 bước); xem [kết quả](reports/demo_output/a-direct-runner/summary.json). Bộ kiểm thử hiện tại **68 passed**. Gói [submission-A-nguoi-5.zip](reports/submission-A-nguoi-5.zip) chứa script/test mới, báo cáo và cả bằng chứng Web lẫn trực tiếp.
