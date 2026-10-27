# Báo cáo — Memory & Context Engineering

**Cập nhật ngày 27/10/2026:** đã chạy UI core và A/B1/B2 bằng Gemini `gemini-3.1-flash-lite` prompt mode, cùng sandbox Docker thật; có ảnh và raw events trong [nghiệm thu live](ui-live-acceptance.md). Native B2 đếm sai được giữ nguyên như một kết quả đo. Đối chứng B1 đã chạy model thật; baseline bị 429 ở bước 6. Toàn suite cuối đạt **120 passed, 1 skipped**; Web riêng 33 passed.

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
       ├ CompactionPlugin  [đã có trong cây mã]
       └ CodeModePlugin    [đã có trong cây mã]
       │ Event(type, data)
       ▼
SSE (threadpool) → Chat / Tool calls / Memory / Context / Token chart
```

Core tự điều phối loop, đăng ký tool từ type hints và docstring. Factory import plugin trễ; không bật plugin thì không cần import module tương ứng để core chạy. Native mode dùng schema tool của API; prompt mode mô tả tool trong prompt và parse phản hồi. Khả năng chạy mỗi provider/model còn phụ thuộc tương thích endpoint và tool calling thực tế.

Backend dùng threadpool cho generator đồng bộ để không chặn event loop. SSE trả event agent theo thời gian phát sinh; khi bật LLM_STREAM, core có thể phát thêm text_delta. Session nằm trong RAM; các thao tác trên cùng session phải tuần tự. API key không thuộc trạng thái trả về cho client. Frontend không cần framework/build step; dữ liệu tool và checkpoint hiển thị như văn bản để tránh thực thi HTML từ model.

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

Lần chạy lại ngày 27/10 qua UI thật đạt 16 kiểm tra cấu trúc, 5 lượt: [summary](demo_output/ui-live-2026-10-27/memory-summary.json), [raw events](demo_output/ui-live-2026-10-27/memory-records.json). Ảnh dưới là lần mới, tách khỏi ảnh lịch sử phía trên.

![Memory injected ngày 27/10](demo_output/ui-live-2026-10-27/memory-step-2.png)

![JWT superseded/cookie active ngày 27/10](demo_output/ui-live-2026-10-27/memory-step-3.png)

## 4. Challenge B1 — Manage

Thiết kế theo [spec B1](../docs/tasks/B1-compact.md): trigger theo ngưỡng context, budget tool output, milestone và nút Compact. Pipeline archive/prune → truncate → checkpoint cấu trúc → rebuild; giữ trọn cặp assistant tool_calls và tool results. Checkpoint phải giữ mục tiêu, trạng thái, ràng buộc, phát hiện, cách đã thử, file và bước kế tiếp.

Kịch bản UI thật ngày 27/10: điều tra refresh-token race condition, ghi nhớ hai cách TTL/retry, compact và hỏi lại lỗi/cách đã thử/bước tiếp mà không đọc log lại. Đã bổ sung đối chứng truncate bằng model thật qua script demo gốc, tách khỏi kịch bản UI.

| Chỉ số đã ghi nhận | Baseline truncate thật qua script | Compaction thật qua UI |
|---|---|---|
| Token history trước xử lý (ước lượng) | 142.915 (truncate đầu) | 6.259 (auto đầu) |
| Token sau prune | Không áp dụng | Chưa đo |
| Token sau xử lý (ước lượng) | 188 (truncate đầu) | 4.464 (auto đầu) |
| Nhớ lỗi / 2 cách thử / bước tiếp | Nhớ retry, bỏ sót TTL ở bước 5 | Có, recall không đọc log lại |
| cached_tokens trước/sau | Chưa đo | Chưa đo |

Hai cột trên thuộc hai đường chạy khác nhau, không dùng tỷ lệ token của bảng này để so sánh hiệu suất. Đối chứng script cùng model có bảng riêng phía dưới.

Kiểm tra đường ống **OFFLINE / FakeClient ngày 27/10**, chạy trong thư mục dữ liệu tạm, có [JSON compaction](demo_output/b1-offline-verification/compaction.json) và [JSON baseline](demo_output/b1-offline-verification/baseline.json). Các số dưới là ước lượng `count_tokens(history)` từ script, không phải usage provider:

| Thao tác offline | Trước | Sau | History hợp lệ cuối kịch bản |
|---|---:|---:|---|
| Compaction thủ công, bước 4 | 775 | 372 | Có |
| Baseline truncate, bước 2 | 141.194 | 200 | Có |
| Baseline truncate, bước 4 | 352 | 211 | Có |

Checkpoint fixture có đủ goal/current state/constraints/findings/failed attempts/files/next action; giữ “backward compatible”, hai cách đã thử TTL và retry, bước tiếp xem locking/rotate. Đây là nội dung FakeClient soạn sẵn. Câu trả lời giả ở bước 5 của baseline vẫn ghi “có CHECKPOINT” dù `checkpoint=null`, cho thấy không thể dùng đáp án fixture này để kết luận chất lượng ghi nhớ hoặc so sánh model. Chưa có số token riêng sau prune trong JSON này.

Kết quả thật có [compactions/checkpoint](demo_output/ui-live-2026-10-27/b1-compactions.json): auto 6.259 → 4.464; manual 4.594 → 4.617; auto sau câu tiếp 4.768 → 2.672. Lần manual tăng 23 token vì checkpoint mới dài hơn và không có output để prune; không thể hứa mọi compact đều giảm. Đây là số đếm history ước lượng, không phải usage provider. [Recall](demo_output/ui-live-2026-10-27/b1-recall.json) giữ refresh race, TTL/retry, backward compatible và hướng serialize/lock mà không gọi lại tool đọc log.

![Checkpoint/biểu đồ B1 thật](demo_output/ui-live-2026-10-27/b1-after-compact.png)

Checkpoint UI thực có đủ 7 trường; phần findings ghi log đã xem chỉ có PASSED, không được coi đó là kiểm chứng toàn bộ file log đều pass. Số sau prune riêng chưa có; compact đổi prefix có thể ảnh hưởng prompt cache.

Đối chứng **model thật** qua demo script có [summary](demo_output/b1-live-comparison-2026-10-27/summary.json), [compaction](demo_output/b1-live-comparison-2026-10-27/compaction.json) và [baseline](demo_output/b1-live-comparison-2026-10-27/baseline.json). Cả hai dùng Gemini prompt mode; adapter chỉ áp dụng lúc chạy, không sửa script/core/plugin. `try_fix` là mô phỏng tình huống, không sửa source thật.

| Phương án | Số call thành công | Prompt provider | Completion | Recall bước 5 |
|---|---:|---:|---:|---|
| Compaction | 32 | 75.644 | 5.349 | Nhớ TTL + retry, không đọc log lại |
| Truncate baseline | 16 | 1.570.439 | 2.053 | Nhớ retry, bỏ sót TTL |

Compaction milestone giảm history ước lượng 2.893 → 605, 2.048 → 645, 1.549 → 811, 1.848 → 1.570. Checkpoint giữ tên test lỗi, `SessionStore.rotate`/`oldToken`, các cách TTL/retry thất bại, yêu cầu backward compatible và bước tiếp kiểm tra stale token ở `session.ts`. Baseline bước 6 gặp **429 input limit 250.000 token/phút**, không hoàn thành; không coi tổng token là chi phí hai tác vụ hoàn thành tương đương. Usage provider estimated=false; số call khác nhau, model không tất định. History hợp lệ cả hai không tự chứng minh câu trả lời đúng.

## 5. Challenge B2 — Reuse / Code Mode

Triển khai theo [spec B2](../docs/tasks/B2-codemode.md): model sinh code gọi helper xử lý log trong Docker, chỉ đưa kết quả tổng hợp vào context. Native baseline đọc toàn bộ log qua tool. `codemode/sandbox.py` cấu hình không mạng, filesystem/read-only mounts, user 1000, bỏ capabilities, timeout và giới hạn CPU/RAM/PID; helper giới hạn đường dẫn dưới `/data`.

Bảng dưới tổng hợp từ **báo cáo bàn giao có sẵn** [bench_codemode.md](bench_codemode.md), dùng model `ag/gemini-3.8-flash-high`, 101.958 dòng log, seed 42. Đây không phải benchmark chạy lại ngày 27/10. Prompt là tổng usage qua các lượt; request bị provider từ chối có ước lượng riêng trong báo cáo nguồn.

| Câu hỏi | Native prompt token đã ghi nhận | Code Mode prompt token | Code Mode đúng theo báo cáo |
|---|---:|---:|---|
| Service nhiều ERROR nhất | 8.016, rồi vượt context | 9.068 | Có |
| 3 mã lỗi nhiều nhất | 8.029, rồi vượt context | 9.627 | Có |
| Lần đầu connection pool exhausted | 7.995, rồi vượt context | 24.045 | Có |
| request_id timeout ở gateway/auth | 1.462.480, rồi vượt context | 13.613 | Có |

Native không hoàn thành cả bốn câu nên không tính tỷ lệ tiết kiệm trên hai lượt trả lời thành công tương đương. Code Mode hoàn thành các câu trong cấu hình bàn giao trong khi native vượt context. Cần chạy nhiều lần/cấu hình khác để đánh giá rộng hơn.

Ví dụ bàn giao `run_code` dùng `tools.list_files`, `tools.read_file` và `Counter` đếm ERROR; stdout ngắn: `{'auth': 433, 'gateway': 402, 'inventory': 383, 'orders': 538, 'payments': 2001}`. Code đầy đủ và output được giữ trong báo cáo benchmark.

| Thử nghiệm bảo mật bàn giao | Kết quả ghi trong báo cáo |
|---|---|
| Kết nối mạng | Network is unreachable |
| Ghi `/data/x` | Read-only file system |
| Helper đọc `../etc/passwd` | PermissionError đường dẫn không hợp lệ |
| Đọc `/etc/shadow` | Permission denied |
| Vòng lặp vô hạn | Timeout sau 5 giây |
| Cạn RAM | Exit 137, có thể hết bộ nhớ |

Lần UI thật ngày 27/10 dùng Gemini `gemini-3.1-flash-lite`, seed 42, **7.660 dòng**, khác bộ 101.958 dòng của benchmark bàn giao. Đáp án payments = **152 ERROR**. Code Mode trả 152 đúng với tổng prompt **1.808**, completion 173; native trả **14 sai**, tổng prompt **423.832**, completion 655. Cả hai cached 0, estimated=false. Không tính tỷ lệ tiết kiệm như so sánh cùng chất lượng vì native sai. [Raw Code Mode](demo_output/ui-live-2026-10-27/b2-codemode.json), [raw native](demo_output/ui-live-2026-10-27/b2-native_log_tools.json), [đáp án](demo_output/ui-live-2026-10-27/log-answers.json).

![Code Mode thật với output ngắn](demo_output/ui-live-2026-10-27/b2-codemode.png)

![Native thật đưa raw log vào context](demo_output/ui-live-2026-10-27/b2-native_log_tools.png)

Sáu thử nghiệm bảo mật trong bảng trên đã được chạy lại trong Docker thật và cho cùng loại kết quả; [raw output mới](demo_output/ui-live-2026-10-27/sandbox-security.json). Không suy rộng thành bảo đảm chặn mọi cách đọc filesystem container. Chi tiết kịch bản và ảnh ở [nghiệm thu live](ui-live-acceptance.md).

## 6. Đánh giá và giới hạn

Toàn suite cuối với Docker: **120 passed, 1 skipped, 271 warnings trong 119,51 giây**, exit 0. Skip duy nhất test symlink do Windows thiếu quyền tạo symlink; các test Docker đã chạy. [Log pytest cuối](demo_output/ui-live-2026-10-27/pytest-final.txt) lưu phần kết quả cuối, không gồm toàn bộ dòng tiến độ trước đó. `tests/test_web.py` riêng đạt **33 passed**.

Diagnostic lịch sử: trước sửa test có 119 passed/1 failed/1 skipped do startup container vượt timeout test KeyError 3 giây. Người dùng đã cho phép sửa riêng test: output/lỗi thông thường dùng 15 giây, vòng lặp vô hạn giữ 3 giây; production không đổi. Test từng lỗi chạy riêng đạt 1 passed, sau đó toàn suite pass như trên.

Chrome headless đạt **33 kiểm tra browser fixture**, không có page errors: 17 Memory, 13 core/context/stream/cancelled, 3 light/dark/mobile. Có [ảnh fixture](ui-verification-2026-10-27.png) và [JSON fixture](demo_output/ui-verification-2026-10-27.json), tách khỏi [summary UI/model thật](demo_output/ui-live-2026-10-27/summary.json). UI/model thật core/A/B1/B2 và sáu thử nghiệm sandbox đã chạy; summary tích hợp passed không có nghĩa native baseline đúng. Xem [nghiệm thu UI](ui-task-verification.md).

`scripts/demo_all.py` lưu log và summary, ghi rõ script missing/stub thay vì xem là pass; exit 2 nghĩa còn phụ thuộc chưa có, exit 1 nghĩa lỗi/timeout. `reports/demo_output/` là bằng chứng trạng thái chạy, không tự thay thế bảng benchmark và ảnh thực nghiệm.

Hạn chế còn lại: B1 baseline bước 6 không hoàn thành vì rate limit, chưa kiểm tra provider local, test symlink cần quyền Windows; lần UI B2 mới chỉ chạy câu service nhiều ERROR nhất, không thay benchmark cả bốn câu đã bàn giao. Người dùng đã cấp key và yêu cầu tạo `.env` được ignore, đồng thời cho phép sửa riêng timeout test sandbox; production core/plugin không đổi. Docker Desktop Linux đã chạy và image đã build. UI không có đăng nhập hoặc lưu session lâu dài. Core có tool đọc file trong thư mục làm việc; demo giới hạn localhost. Hướng mở rộng: sub-agent bọc thành tool, retrieval/vector memory, prompt cache (Challenge C), quản lý vòng đời session bền vững.

## 7. Phân công thực tế

| Người | Phần việc theo tài liệu | Tình trạng tích hợp |
|---|---|---|
| 1 | Core loop, client, config, hooks, registry, CLI | Core có sẵn trong repo |
| 2 | Persistent memory + demo | Plugin đã merge upstream; demo_memory.py đã bổ sung, có cả đường chạy trực tiếp và Web |
| 3 | Compaction + demo | Có checkpoint/recall UI thật và đối chứng script thật; baseline dừng 429 ở bước 6 |
| 4 | Logs + Code Mode + sandbox + benchmark | Có benchmark bàn giao và lần UI/sandbox thật mới; Docker tests đã chạy, toàn suite 120 passed/1 skipped |
| 5 | Web UI, API test, demo runner, README, báo cáo | Đã có ảnh/raw events UI thật core/A/B1/B2; Web 33 test pass |

Checklist và phần còn lại ở [demo-checklist.md](demo-checklist.md). Ảnh và raw data mới đủ minh chứng luồng UI A/B1/B2; vẫn ghi rõ lỗi test Docker và các giới hạn thực nghiệm thay vì đóng toàn bộ nghiệm thu như mọi tiêu chí đã pass.


Cập nhật script Người 2: `scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt. [Log và summary lịch sử](demo_output/a-direct-runner/summary.json) thuộc bàn giao ngày 22/10. Gói ZIP A lịch sử không thay thế cây mã và tài liệu tích hợp mới.
