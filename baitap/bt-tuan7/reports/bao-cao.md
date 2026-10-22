# Báo cáo — Memory & Context Engineering

**Trạng thái ngày 22/10/2026: phần A của Người 5 đã tích hợp và chạy Gemini thật; B1/B2 còn là bản thảo chờ plugin.** Kết quả A có event/state/usage, ảnh UI và kiểm tra câu trả lời. Không coi thiết kế hoặc fixture của B1/B2 là kết quả thực nghiệm.

## 1. Bài toán

Ba vấn đề trong đề bài là Remember (ghi nhớ quy ước dự án qua session), Manage (giữ context gọn và bảo toàn trạng thái công việc) và Reuse (tái sử dụng thông tin/kết quả xử lý thay vì đưa lặp raw data vào context). Nhóm triển khai hướng A, B1 và B2 trên một core agent chung; prompt caching và Challenge C chưa thuộc phạm vi triển khai.

## 2. Kiến trúc thực tế

```text
CLI / Web HTML+JS
       │ cấu hình + câu hỏi
       ▼
FastAPI session RAM ── lock mỗi session
       │ build_agent(config, Features)
       ▼
Agent.run_iter → LLMClient.chat → OpenAI-compatible provider
       ▲              │ tool calls
       └ ToolRegistry.execute ←┘
       │ hooks + emit
       ├ MemoryPlugin      [đã tích hợp upstream]
       ├ CompactionPlugin  [chờ Người 3]
       └ CodeModePlugin    [chờ Người 4]
       │ Event(type, data)
       ▼
SSE (threadpool) → Chat / Tool calls / Memory / Context / Token chart
```

Core tự điều phối loop, đăng ký tool từ type hints và docstring. Factory import plugin trễ; không bật plugin thì các stub không ngăn core chạy. Native mode dùng schema tool của API; prompt mode mô tả tool trong prompt và parse phản hồi. Khả năng chạy mỗi provider/model còn phụ thuộc tương thích endpoint và tool calling thực tế.

Backend dùng threadpool cho generator đồng bộ để không chặn event loop. SSE trả event agent theo thời gian phát sinh, không trả từng token. Session nằm trong RAM; các thao tác trên cùng session phải tuần tự. API key không thuộc trạng thái trả về cho client. Frontend không cần framework/build step; dữ liệu tool và checkpoint hiển thị như văn bản để tránh thực thi HTML từ model.

Usage phân biệt `last_usage` và `usage_total`; context bar lấy `last_usage.prompt_tokens / context_limit`. Số liệu ước lượng phải có nhãn `estimated`, không được coi là đo token chính xác của provider. Biểu đồ phản ánh từng `llm_response`; token sau compact được xác nhận ở lời gọi LLM tiếp theo, còn event compact có số trước/sau do plugin cung cấp.

## 3. Challenge A — Remember (đã nghiệm thu phần Người 5)

Chi tiết thiết kế, phạm vi Người 5, cách tái hiện và nghiệm thu: [báo cáo A](phan-A-nguoi-5.md). MemoryPlugin/MemoryStore dùng nguyên bản `baitap/main` tại `e921d6a`; Người 5 chỉ ghép Web/API, provider transport, hiển thị, test và demo.

Lần chạy thật ngày 22/10/2026 dùng Gemini `gemini-3.1-flash-lite`, tool mode `prompt`, context limit 32.000 và database riêng. Lớp `web/provider.py` gộp memory/system và hướng dẫn tool thành một system message. Đây là điều chỉnh giao tiếp provider, không thay logic memory.

| Bước | Kết quả thật |
|---|---|
| Chốt quy ước | 6 memory_write, lưu PostgreSQL/TypeScript/REST/snake_case/prefix /v1/JWT |
| Session mới hỏi endpoint | Inject đủ 6 quy ước; trả schema PostgreSQL và TypeScript GET /v1/users |
| JWT → cookie | memory_search + memory_supersede; JWT #6 superseded_by #7, có lý do dễ revoke |
| Session mới hỏi middleware | Inject session_cookie, snippet đọc req.cookies['session_id'] |
| Hỏi lịch sử | memory_read; trả lời trước đây JWT, đổi để dễ revoke |

![Memory injected ở session 2, đọc lại event thật](a-session-2-context.png)

![JWT superseded cùng metadata](a-session-3-superseded.png)

![Context cookie ở session mới, đọc lại event thật](a-session-4-context.png)

Ảnh có nhãn “xem lại event thật” là hiển thị lại event đã ghi từ model thật, không phải fixture. Bảng memory đọc kho hiện tại, còn injected là context tại lúc mở session. [Ảnh chụp trực tiếp session 2](a-session-2-injected.png), [history](a-session-4-history.png), [raw dữ liệu](demo_output/a-live/browser-records.json) và [summary](demo_output/a-live/summary.json) được giữ để đối chiếu. 5 bước và 16 kiểm tra cấu trúc đạt; câu trả lời đã được đọc riêng.

Sau thay đổi có 7 phiên bản memory: 6 active, 1 superseded. Index 255 ký tự so với tổng topic Markdown 1.099 ký tự, minh họa progressive disclosure. Tổng usage core qua 4 session là 11.289 prompt / 895 completion / 0 cached, estimated=false; không bao gồm usage extractor. Bảng theo bước trong báo cáo A phân biệt hàng lũy kế session.

Giới hạn: đây là một lần thực nghiệm cloud, chưa đánh giá nhiều model/local. Native Gemini yêu cầu thought signature core chưa bảo toàn, nên dùng prompt mode. Trước khi gộp system đã có lượt sai tool JSON/quy ước; lưu riêng diagnostic, không tính là pass. Extractor phụ thuộc chất lượng model và có thể ghi nhầm từ câu trả lời assistant. Code model sinh là snippet minh họa, chưa phải backend auth hoàn chỉnh.

## 4. Challenge B1 — Manage

Thiết kế theo [spec B1](../docs/tasks/B1-compact.md): trigger theo ngưỡng context, budget tool output, milestone và nút Compact. Pipeline archive/prune → truncate → checkpoint cấu trúc → rebuild; giữ trọn cặp assistant tool_calls và tool results. Checkpoint phải giữ mục tiêu, trạng thái, ràng buộc, phát hiện, cách đã thử, file và bước kế tiếp.

Kịch bản cần kiểm chứng: điều tra refresh-token race condition với log 7000 dòng; thử tăng TTL và retry không thành công; compact; hỏi lại lỗi/cách đã thử/bước tiếp mà không đọc log lại. So sánh với truncate thô trên cùng dữ liệu và cấu hình.

| Chỉ số cần đo | Baseline truncate | Compaction |
|---|---|---|
| Prompt token trước xử lý | Chưa đo | Chưa đo |
| Token sau prune | Không áp dụng | Chưa đo |
| Token sau rebuild | Chưa đo | Chưa đo |
| Nhớ lỗi / 2 cách thử / bước tiếp | Chưa kiểm chứng | Chưa kiểm chứng |
| cached_tokens trước/sau | Chưa đo | Chưa đo |

**Chờ Người 3:** plugin, `demo_compact.py`, checkpoint thực, bảng token và đối chứng. Chưa kết luận giảm context hoặc bảo toàn chất lượng. Checkpoint có thể bỏ sót/bịa; compact đổi prefix có thể ảnh hưởng prompt cache nên cần ghi usage thực khi provider trả.

## 5. Challenge B2 — Reuse / Code Mode

Thiết kế theo [spec B2](../docs/tasks/B2-codemode.md): model sinh code gọi helper xử lý log trong Docker, chỉ đưa kết quả tổng hợp vào context. Native baseline đọc toàn bộ log qua tool. Sandbox dự kiến không mạng, filesystem read-only, log mount read-only, user không đặc quyền, timeout và giới hạn tài nguyên. Đây là yêu cầu thiết kế, chưa phải bảo đảm bảo mật đã thử nghiệm.

| Câu hỏi | Native prompt token | Code Mode prompt token | Đúng so với đáp án |
|---|---|---|---|
| Service nhiều ERROR nhất | Chưa đo | Chưa đo | Chưa kiểm chứng |
| 3 mã lỗi nhiều nhất | Chưa đo | Chưa đo | Chưa kiểm chứng |
| Lần đầu connection pool exhausted | Chưa đo | Chưa đo | Chưa kiểm chứng |
| request_id timeout ở gateway/auth | Chưa đo | Chưa đo | Chưa kiểm chứng |

**Chờ Người 4:** generator có seed/đáp án, Docker image/runtime, benchmark, code model sinh và output thực, kết quả chặn mạng/ghi log/timeout/RAM. Cần ghi rõ provider/model, context limit, seed, phiên bản image và thời gian chạy. Native vượt context phải ghi nhận đúng trạng thái; không gán số token hoặc tỷ lệ tiết kiệm giả.

## 6. Đánh giá và giới hạn

Backend/UI, kiểm thử và phần A của Người 5 đã hoàn thành. Toàn bộ pytest hiện đạt **68 passed** trên Python 3.14 (cảnh báo deprecation dependency); browser fixture có 17 assertions pass. Fixture kiểm tra regression giao diện, còn kết quả A ở trên chạy qua Gemini thật và plugin SQLite thật. Uvicorn khởi động thành công; database nghiệm thu A được tách khỏi kho làm việc.

`scripts/demo_all.py` lưu log và summary, ghi rõ script missing/stub thay vì xem là pass; exit 2 nghĩa còn phụ thuộc chưa có, exit 1 nghĩa lỗi/timeout. `reports/demo_output/` là bằng chứng trạng thái chạy, không tự thay thế bảng benchmark và ảnh thực nghiệm.

Chưa hoàn tất ở phạm vi toàn bài: thực nghiệm B1/B2, checkpoint/benchmark/bảo mật sandbox và xác nhận provider local. Phần A đã có demo 5 bước, ảnh và usage cloud thật. UI không có đăng nhập hoặc lưu session lâu dài. Core có tool đọc file trong thư mục làm việc; demo giới hạn localhost. Hướng mở rộng: sub-agent bọc thành tool, retrieval/vector memory, prompt cache (Challenge C), quản lý vòng đời session bền vững.

## 7. Phân công thực tế

| Người | Phần việc theo tài liệu | Tình trạng tích hợp |
|---|---|---|
| 1 | Core loop, client, config, hooks, registry, CLI | Core có sẵn trong repo |
| 2 | Persistent memory + demo | Plugin đã merge upstream; demo_memory.py đã bổ sung, có cả đường chạy trực tiếp và Web |
| 3 | Compaction + demo | Chờ bàn giao; hiện stub |
| 4 | Logs + Code Mode + sandbox + benchmark | Chờ bàn giao; hiện stub |
| 5 | Web UI, API test, demo runner, README, báo cáo | Phần A hoàn thành với Gemini thật; B1/B2 chờ plugin |

Checklist chụp minh chứng và thông tin cần thu thập nằm ở [demo-checklist.md](demo-checklist.md). Phần A đã có dữ liệu thật và có thể nộp riêng; bản tổng hợp cả B1/B2 chỉ chốt sau khi có số đo/ảnh còn thiếu.


Cập nhật bổ sung script Người 2: `scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt. [Log và summary mới](demo_output/a-direct-runner/summary.json); toàn bộ pytest **68 passed**. Gói ZIP đã được tạo lại, không còn thiếu script demo A trực tiếp.
