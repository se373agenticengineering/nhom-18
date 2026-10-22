# Bàn giao phần A — Người 5

**Trạng thái: hoàn thành phần A của Người 5, đã chạy Gemini thật ngày 22/10/2026.** Phạm vi theo `docs/tasks/UI-demo-baocao.md`: Web UI/API, ghép plugin, kiểm thử, demo và báo cáo. Không triển khai lại logic memory của Người 2. B1/B2 không thuộc lần nghiệm thu này.

## 1. Nền code và phạm vi thay đổi

Đã lấy và `git pull --ff-only origin baitap/main` tại commit `e921d6a3717f1f5afdcb28501b137d4e474cb909`, nhánh làm việc `baitap/bt-tuan7-web`. Bản trước khi đồng bộ được sao lưu ở thư mục sibling `nhom-18-before-sync-20261022-204355`. Plugin memory và các test Người 2 lấy nguyên từ upstream. `git diff` cho `agent/`, `memory/`, `context/`, `codemode/` rỗng.

Các thay đổi Người 5:

- `web/app.py`: session RAM, lock 409, chat SSE qua threadpool, end/extractor events, state và memory API. Liệt kê mọi topic và lịch sử qua API công khai của MemoryStore vì `search("")` của bản merge trả rỗng. Lọc topic chính xác để tránh trùng `auth`/`authentication`.
- `web/provider.py`: lớp Gemini transport gộp system context/memory và hướng dẫn tool của core thành một system message trong prompt mode; giữ nguyên dữ liệu và schema core sinh ra.
- `web/static/`: cấu hình, chat, tool calls, Memory/Context, token bar/chart. Memory injected riêng với kho hiện tại; tự refresh; superseded mờ, có ID/nguồn/session/thời điểm/lý do/bản thay thế; lỗi tool và extractor hiển thị rõ.
- `scripts/demo_web_memory.py`: ghép demo A qua Web API thật, không viết logic memory; thu 5 bước, state/usage/store/end events, đánh giá cấu trúc và xuất summary.
- `scripts/demo_all.py`: hỗ trợ `--only memory --web-url ...` để ghép demo Web A; đã bổ sung `scripts/demo_memory.py` cho đường chạy trực tiếp theo nhiệm vụ Người 2, không cần server. Đường chạy B1/B2 không thay đổi.
- `tests/test_web.py`, browser fixture/driver trong `web/tests/`, README và báo cáo.

Web tắt transcript core dù có `AGENT_LOG_DIR`, bảo đảm session Web ở RAM. Key demo chỉ được đưa vào môi trường tiến trình server, không lưu `.env`, source hay báo cáo.

## 2. Môi trường và cách chạy lại

| Thuộc tính | Giá trị lần chạy thật |
|---|---|
| Provider | Gemini API, OpenAI-compatible endpoint |
| Model | `gemini-3.1-flash-lite` |
| Tool mode | `prompt` |
| Context limit | 32.000 |
| Max turns / retry | 16 / 3 |
| Parallel tools | Tắt cho lần demo |
| Python | 3.14 trên Windows |
| Database riêng | `data/ui-demo-A-adapted/data/memory.db` (không đưa vào gói nộp) |
| UI server demo | `http://127.0.0.1:8770` |

Hướng dẫn cấu hình key và chạy server ở [README](../README.md). Để tái hiện sạch, mở server từ thư mục demo riêng với `PYTHONPATH` trỏ về `baitap/bt-tuan7`; `data/` của plugin được tạo tương đối với thư mục đó. Không xóa kho đang dùng.

Có thể chạy bằng UI theo kịch bản bên dưới, hoặc thu dữ liệu qua API:

```powershell
python scripts/demo_web_memory.py --url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --out reports/demo_output/a-rerun
python scripts/demo_all.py --only memory --web-url http://127.0.0.1:8000 --model gemini-3.1-flash-lite --tool-mode prompt --timeout 1800 --out reports/demo_output/a-runner
```

Các script dùng credential của server. Chạy lại sẽ gọi model thật và ghi thêm memory; không dùng kho cần giữ nguyên để đo lại từ đầu. Kết quả bàn giao được thu trực tiếp qua các form của trình duyệt bằng `web/tests/memory-live.js`, không dùng FakeClient hoặc HTTP fixture.

## 3. Kịch bản và kết quả thật

| Bước | Thao tác | Kết quả quan sát |
|---|---|---|
| 1 — session mới | Chốt PostgreSQL, TypeScript, REST, snake_case, prefix /v1, JWT | 6 lời gọi `memory_write`, 6 bản active; session kết thúc có `memory_extracted` |
| 2 — session mới | Hỏi endpoint danh sách user và schema, không nhắc lại các giá trị quy ước | Inject đủ 6 quy ước; model trả schema PostgreSQL, snippet TypeScript `GET /v1/users`, JSON dùng `created_at` |
| 3 — session mới | Đổi sang session cookie để dễ revoke | `memory_search` rồi `memory_supersede`; JWT #6 thành superseded, trỏ tới cookie #7, có lý do |
| 4 — session mới | Hỏi middleware đăng nhập | Inject `auth.method=session_cookie`, không còn JWT trong index; snippet TypeScript đọc `req.cookies['session_id']` |
| 5 — cùng session 4 | Hỏi auth trước đây và lý do đổi | Gọi `memory_read`; trả lời trước đây JWT, đổi sang cookie để dễ revoke |

[Summary chạy thật](demo_output/a-live/summary.json): **5 bước, 16 kiểm tra cấu trúc đạt**, kèm đánh giá thủ công câu trả lời. [Raw browser records](demo_output/a-live/browser-records.json) lưu event/state/table nguyên bản từ backend. Từng bước có `step-N.json` và `step-N-answer.md` trong cùng thư mục. Bốn session có ID khác nhau; bước 4/5 dùng chung session cuối.

### Minh chứng UI

![Session 1 gọi memory_write thật](a-session-1-tools.png)

![Session 2: đọc lại context thật có JWT và endpoint đúng quy ước](a-session-2-context.png)

Ảnh context session 2 được dựng lại từ **event thật đã ghi**, có nhãn “xem lại event thật”; không gọi model lần nữa và không giả lập API. Bảng kho trong ảnh đọc trực tiếp kho hiện tại (đã đổi cookie), còn injected thuộc session 2 (JWT). [Ảnh chụp trực tiếp lúc session 2 vừa kết thúc](a-session-2-injected.png) và raw JSON được giữ để đối chiếu.

![Session 3: JWT superseded, nguồn, lý do và ID thay thế](a-session-3-superseded.png)

![Session 4: context cookie và middleware từ lượt thật đã ghi](a-session-4-context.png)

![Session 4b: memory_read và giải thích lịch sử](a-session-4-history.png)

Ảnh `ui-memory-mock.png` cũ chỉ là fixture kiểm tra UI, không dùng làm bằng chứng model thật trong lần nghiệm thu này.

### Bảng auth sau thay đổi

| ID | topic.key | Giá trị | Trạng thái | Thay bởi | Nguồn | Created at (UTC) |
|---|---|---|---|---|---|---|
| 6 | auth.method | JWT | superseded | 7 | agent | 2026-10-22 14:05:40 |
| 7 | auth.method | session_cookie | active | — | agent | 2026-10-22 14:07:56 |

Lý do lưu trên bản #6: “Dễ dàng thu hồi (revoke) phiên đăng nhập so với JWT.” Sau thay đổi có 7 phiên bản, 6 active và 1 superseded; chỉ một bản active cho `auth.method`.

Index Markdown cuối dài **255 ký tự**; tổng nội dung topic Markdown dài **1.099 ký tự**, gồm nguồn và lịch sử. Đây là số ký tự từ renderer thật; không gọi là số token provider. Memory index ngắn được inject, lịch sử được nạp khi model gọi `memory_read`.

### Usage provider

| Bước | Prompt | Completion | Cached |
|---|---:|---:|---:|
| 1 | 2.513 | 209 | 0 |
| 2 | 1.143 | 324 | 0 |
| 3 | 3.620 | 115 | 0 |
| 4 | 1.138 | 167 | 0 |
| 5 (lũy kế session 4) | 4.013 | 247 | 0 |

Đây là `usage_total` core báo, `estimated=false`. Bước 5 cộng dồn cả bước 4, không cộng hai hàng này lần nữa. Tổng các session: **11.289 prompt / 895 completion / 0 cached**. Usage extractor cuối session không được core cộng vào các số này; không dùng bảng để tính tổng phí API.

## 4. Kiểm thử và nghiệm thu Người 5 cho A

- [x] Pull bản mới nhất và tích hợp MemoryPlugin upstream; không sửa logic Người 2.
- [x] Server boot, core chat/tool loop, SSE, session mới và lock đồng thời 409.
- [x] `/api/memory` hiển thị active + superseded từ store thật; metadata và injected hiển thị đúng.
- [x] Kết thúc session gọi extractor, trả event và tạo được session mới.
- [x] API key không nằm trong response/state, không ghi transcript; test che key và không ghi file.
- [x] Token bar/chart, nhãn estimated; lỗi tool/store/extractor hiển thị rõ.
- [x] **68 pytest pass** (gồm test core/memory upstream và Web), không gọi API thật trong pytest.
- [x] **17 browser fixture assertions pass**, chỉ dùng cho regression UI; live demo là bộ dữ liệu riêng.
- [x] Kiểm tra desktop và mobile; có ảnh/log model thật và README/báo cáo A.

Browser test/driver: `web/tests/memory-ui.js` là fixture; `web/tests/memory-live.js` gọi form/API thật. Chạy `node --check` cho JS và `git diff --check` đều đạt. Môi trường Python 3.14 có cảnh báo deprecation dependency, không có test fail.

## 5. Hạn chế và quyết định tích hợp

- Gemini native mới yêu cầu thought signature, core chưa bảo toàn dữ liệu này; lần thử native bị lỗi. Gemini 2.5 Flash bị API từ chối với tài khoản này, Gemini 3.8 Flash có lượt 503. Lần được nghiệm thu dùng 3.1 Flash Lite + prompt + SDK retry.
- Trước lớp gộp system context, có lượt model bỏ quy ước/sai JSON tool, rồi trả endpoint `/api/users`. Lượt đó **không đạt**, giữ riêng trong [diagnostic](demo_output/a-attempts/before-protocol-guard.json). Sau chuyển đổi, 5 bước và đánh giá câu trả lời đạt. Đây là kết quả một lần chạy, không phải thống kê độ tin cậy mọi model.
- Chất lượng extractor phụ thuộc model; một lượt thử lỗi từng ghi nhầm quy ước từ câu trả lời assistant. Phần Người 5 hiển thị nguyên trạng, không sửa/extract memory thay Người 2. Database nghiệm thu cuối được tạo sạch và kiểm tra lại 6 quy ước.
- Code endpoint/middleware là snippet minh họa áp dụng quy ước, chưa phải ứng dụng auth hoàn chỉnh: middleware còn cần xác minh session trong store, expiry/revoke và cookie security trước khi dùng sản phẩm thật.
- Đã thử một provider cloud (Gemini); chưa thử provider local. Compaction, Code Mode, sandbox, benchmark và các mục nghiệm thu B1/B2 trong spec chung chưa thuộc kết quả A này.

Không commit hoặc push. Có thể nộp source Người 5 cùng báo cáo, ảnh và thư mục `demo_output/a-live/`; không nộp key, `.env`, `data/` hoặc database demo.

## 6. Bổ sung script Người 2 theo yêu cầu nộp chung

Đã thêm `scripts/demo_memory.py` theo `A-memory.md`: gọi `build_agent(Features(memory=True))`, chọn `--db` (mặc định `data/demo_memory.db`), chỉ xóa khi có `--reset`, in injected/tool calls/bảng memory cho đủ 5 bước. Database khởi tạo tạm của factory tách khỏi database được chọn, không đụng kho làm việc mặc định. Gemini prompt mode dùng lại lớp transport đã kiểm thử; không cần Web server.

Thêm `tests/test_demo_memory.py` để kiểm tra luồng thực với plugin/store thật và FakeClient, 4 Agent khác nhau, 5 bước, dữ liệu tùy chọn, Markdown và giới hạn reset. Toàn bộ test mới nhất: **68 passed**; [log pytest cập nhật](demo_output/a-direct-runner/pytest.txt). Plugin/core upstream không thay đổi.

```powershell
python scripts/demo_memory.py --db data/demo_memory.db --reset
python scripts/demo_all.py --only memory --memory-db data/demo_memory.db --reset-memory --out reports/demo_output/a-direct-runner --timeout 1800
```

Kết quả Web A và ảnh ở mục 3 vẫn giữ nguyên, không thay bằng dữ liệu script. Gói ZIP được tạo lại để chứa script/test mới và tài liệu cập nhật.

Kết quả bổ sung ngày 22/10/2026 lúc 21:36 (Asia/Saigon): chạy `demo_all.py --only memory` qua script trực tiếp với Gemini 3.1 Flash Lite / prompt, exit **0**, `demo_memory.py: passed`; đủ **5 bước và 16 kiểm tra đạt**. Đã đọc câu trả lời endpoint/middleware/history và xác nhận cookie vẫn active, JWT superseded sau extractor cuối cùng. Đây là lần chạy riêng, không trộn ID/usage với bộ ảnh Web cũ.

- [Summary runner trực tiếp](demo_output/a-direct-runner/summary.json)
- [Log stdout/stderr script](demo_output/a-direct-runner/demo_memory.log)
- [Summary chi tiết và đánh giá câu trả lời](demo_output/a-direct-runner/memory-direct/summary.json)
- Raw từng bước: `demo_output/a-direct-runner/memory-direct/step-1.json` đến `step-5.json`.

Điểm thiếu `scripts/demo_memory.py` khi nộp chung A đã được xử lý. `demo_all.py` mặc định vẫn có thể báo skipped cho B1/B2 chưa bàn giao; riêng `--only memory` đã chạy đạt bằng script trực tiếp, không cần server Web.
