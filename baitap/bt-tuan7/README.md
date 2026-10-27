# Bài tập tuần 7 — Memory & Context Engineering

Agent Python tự viết loop gọi model → tool → kết quả → model. Nhánh Web dựa trên `baitap/main` commit `e921d6a` (đã merge plugin memory Người 2), phát triển trên `baitap/bt-tuan7-web`.

Các plugin A/B1/B2 và script demo đã có trong cây mã. Ngày 27/10 đã chạy toàn bộ kịch bản UI bằng Gemini thật và Docker, có ảnh/raw events tại [nghiệm thu live](reports/ui-live-acceptance.md). Xem [đối chiếu nhiệm vụ](reports/ui-task-verification.md) và [báo cáo](reports/bao-cao.md); bằng chứng A lịch sử vẫn giữ ở [bàn giao A](reports/phan-A-nguoi-5.md).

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

Core hỗ trợ endpoint OpenAI-compatible. Đã kiểm tra core và A/B1/B2 với `gemini-3.1-flash-lite`, tool mode `prompt`. File `.env` cục bộ đã được tạo theo yêu cầu người dùng; key chỉ nằm trong file này, được ignore và không đưa vào báo cáo. Có thể chạy lệnh Uvicorn trực tiếp để dùng cấu hình đó. Cấu hình bằng môi trường tương đương:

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

Server demo của phiên làm việc hiện mở riêng tại **http://127.0.0.1:8771**; chọn **Prompt**, để trống URL/key/model để dùng `.env`. Tiến trình có sẵn trên cổng 8000 được giữ nguyên. Nếu cần khởi động lại server demo: `python -m uvicorn web.app:app --host 127.0.0.1 --port 8771`.

Log demo đã sẵn trong `data/logs` (chỉ tạo khi chưa có): seed 42, 7.660 dòng, đáp án payments = 152 ERROR; không ghi đè memory hiện có. Bộ này khác benchmark bàn giao 101.958 dòng, nên không trộn số liệu hai lần chạy.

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

`--reset` chỉ xóa database được chỉ định, không xóa kho mặc định `data/memory.db`. Bỏ cờ này để giữ các bản ghi cũ. Script tạo 4 Agent cho 4 session, chạy 5 bước (câu hỏi lịch sử cùng session 4), in injected/tool calls/kết quả/bảng memory và lưu JSON/summary. Markdown sinh cạnh database trong `<db_stem>_md/`. `demo_all.py --only memory` chạy script thật; chế độ mặc định chạy cả A → B1 → B2 theo thứ tự.

## Demo qua Web API và thu log

Server ở trên phải đang chạy. Nên chạy demo trên database riêng: mở server từ một thư mục tạm và đặt `PYTHONPATH` trỏ tới `baitap/bt-tuan7`; plugin dùng `data/` tương đối với thư mục server. Script không tự xóa memory hiện có.

```powershell
python scripts/demo_web_memory.py --url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --out reports/demo_output/a-rerun
python scripts/demo_all.py --only memory --web-url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --timeout 1800 --out reports/demo_output/a-runner
```

`demo_web_memory.py` là phần ghép Người 5: gọi API/SSE thật, mỗi session mới một Agent qua backend; lưu event, state, bảng memory, end events và summary. Script độc lập `demo_memory.py` theo nhiệm vụ Người 2 đã được bổ sung; hai đường chạy dùng cùng kịch bản và tiêu chí kiểm tra. Script kiểm tra tool/injection/store; cần đọc câu trả lời để đánh giá đúng endpoint/middleware. Exit 0 khi kiểm tra cấu trúc đạt, exit 1 khi không đạt hoặc lỗi chạy.

Không có `--web-url`, `demo_all.py` giữ hành vi chạy các script Người 2/3/4 khi đã có; exit 2 nếu còn thiếu/stub, exit 1 nếu lỗi/timeout. Không coi skipped là kết quả thực nghiệm.

## Demo B1/B2 và chạy tổng hợp

Cấu hình `LLM_*` bằng môi trường hoặc `.env.example`; nếu chưa có provider, dùng `--fake` để kiểm tra luồng B1.

```powershell
python scripts/demo_compact.py --fake --out reports/demo_output/b1-offline.json
python scripts/demo_compact.py --out reports/demo_output/b1-live.json
python scripts/demo_compact.py --baseline --out reports/demo_output/b1-baseline-live.json
python scripts/gen_logs.py --out data/logs --seed 42 --test-log
docker build -t bt-tuan7-sandbox:latest codemode
python scripts/bench_codemode.py --logs data/logs --out reports/demo_output/b2-rerun.md
python scripts/demo_all.py --timeout 1800 --out reports/demo_output/all-rerun
```

`--fake` dùng phản hồi soạn trước, không chứng minh model nhớ sau compact. B2 cần Docker kể cả khi dùng `--offline`. Generator tạo lại log trong thư mục được chỉ định; dùng thư mục riêng khi cần giữ dữ liệu cũ. Bảng benchmark bàn giao nằm ở [bench_codemode.md](reports/bench_codemode.md); lệnh trên ghi sang file khác để giữ bằng chứng cũ.

Trên UI, kết thúc session A rồi bật **Compaction · B1** và **Native log tools**, đặt context limit thấp (ví dụ 16000), yêu cầu đọc log và điều tra. Theo dõi biểu đồ, bấm **Compact**, mở tab **Context**, rồi hỏi lỗi/cách đã thử/bước tiếp. Tạo hai session mới lần lượt bật **Code mode · B2** và **Native log tools** để hỏi cùng câu: “Service nào có nhiều dòng ERROR nhất? Bao nhiêu dòng?”. Mở Tool calls để xem `run_code`/code/output so với `read_log`. Không bật Code mode và Native log tools đồng thời. Các bước đã được chạy và chụp ảnh trong [lần nghiệm thu live](reports/ui-live-acceptance.md); lần đó native trả sai số đếm, nên không dùng tỷ lệ token làm so sánh cùng chất lượng.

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

Kiểm thử cuối với Docker: **120 passed, 1 skipped, 271 warnings**, 119,51 giây, exit 0; Web riêng **33 passed**, browser fixture **33 checks**. Skip duy nhất do Windows thiếu quyền tạo symlink. Người dùng đã cho phép sửa timeout riêng test (output/lỗi 15 giây, vòng lặp vô hạn 3 giây), production không đổi. [Log pytest cuối](reports/demo_output/ui-live-2026-10-27/pytest-final.txt) và [nghiệm thu UI/model thật](reports/ui-task-verification.md). Bản A trực tiếp vẫn có [kết quả lịch sử ngày 22/10](reports/demo_output/a-direct-runner/summary.json); gói [submission-A-nguoi-5.zip](reports/submission-A-nguoi-5.zip) là bàn giao A lịch sử, chưa chứa đầy đủ thay đổi tích hợp mới.
