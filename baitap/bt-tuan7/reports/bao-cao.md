# Báo cáo — Memory & Context Engineering

**Cập nhật ngày 27/10/2026:** đã chạy UI core và A/B1/B2 bằng Gemini `gemini-3.1-flash-lite` prompt mode, cùng sandbox Docker thật; có ảnh và raw events trong [nghiệm thu live](ui-live-acceptance.md). Native B2 đếm sai được giữ nguyên như một kết quả đo. Đối chứng B1 đã chạy model thật; baseline bị 429 ở bước 6. Toàn suite cuối đạt **120 passed, 1 skipped**; Web riêng 33 passed.

**Tổng hợp ngày 27/10/2026, đối chiếu code `e348d83`:** B1 cập nhật theo [kết quả test được bàn giao](ket-qua-test-B1.md); B2 đối chiếu code mới và phân biệt benchmark legacy. Lần biên soạn này không chạy lại API hoặc test. Các số liệu UI ở phần A/B2 là bằng chứng đã lưu từ những lần chạy trước.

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

## 4. Challenge B1 — Manage / Compaction

### 4.1. Thiết kế và phạm vi bằng chứng

Bốn trigger theo [spec B1](../docs/tasks/B1-compact.md) là `auto_threshold`, `auto_tool_output`, `milestone` và `manual`. Pipeline: archive/prune → truncate (lưu bản gốc) → tạo checkpoint → rebuild history, bảo toàn cặp tool call/result. Checkpoint gồm goal, current_state, constraints, findings, failed_attempts, files, next_action. Nếu compact không giảm token, code hiện tại giữ history cũ và phát `skipped=True`.

Số liệu sau dẫn từ file B1 người dùng cung cấp, model `ag/gemini-3.8-flash-low`, context limit 16.000. Prompt là usage provider; trước/sau compact là ước lượng history khoảng 4 ký tự/token. Các tên artifact ở cuối phần trích là nguồn do thành viên khai báo, chưa được đính kèm cùng file bàn giao để kiểm tra lại trong lần biên soạn này.

Tổng prompt ghi nhận giảm khoảng 97,83% (90.666 so với 4.183.007); đây là chênh lệch hai session có hành vi và chất lượng khác nhau, không phải tiết kiệm của hai tác vụ hoàn thành tương đương. `try_fix` trong demo mô phỏng sửa lỗi; 6.997/6.997 PASS không có nghĩa đã sửa một backend thật của dự án.

**Đối chiếu trạng thái mới:** bàn giao ghi hai sửa cuối “chưa commit”, nhưng `context/plugin.py` tại `e348d83` đã có `max_protected_tool_tokens=4000` và tính `_schema_est`. Ghi chú bàn giao được giữ nguyên phía dưới để bảo toàn nguồn; trạng thái code hiện tại đã khác thời điểm đó. Lượt UI trong nguồn có thể chỉ nhớ 2/3 test vì đọc thiếu archive; không đồng nhất với recall 3/3 của demo script.

Các ảnh/raw events UI có sẵn dùng model khác (`gemini-3.1-flash-lite`), xem [nghiệm thu lịch sử](ui-live-acceptance.md). Lượt đó có manual compact tăng token và baseline dừng 429 ở bước 6; đây là bằng chứng trước sửa, không thay thế kết quả flash-low dưới đây.

![Checkpoint B1 của lượt UI lịch sử, khác lần đo flash-low](demo_output/ui-live-2026-10-27/b1-after-compact.png)

### 4.2. Kết quả kiểm thử được bàn giao

Các tiểu mục dưới giữ nội dung nguồn để đối chiếu; số mục bên trong theo tài liệu bàn giao.

### 1. Cách test

| # | Cách test | Mục đích |
|---|---|---|
| 1 | `python -m pytest -q` (25 test B1, FakeClient, không gọi API) | 6 mục "Test bắt buộc" của spec + turn dài, output lớn, lỗi LLM, prompt mode |
| 2 | `scripts/demo_compact.py` với LLM thật, 6 bước theo spec mục 5: điều tra lỗi refresh token với log 7 000 dòng (3 test FAILED) → thử tăng TTL → thử retry → compact → hỏi "đã thử gì, bước tiếp?" (cấm đọc lại log) → "làm bước tiếp" | Checkpoint có giữ đủ thông tin không |
| 3 | Cùng kịch bản với `--baseline` (truncate thô: chỉ giữ system + turn cuối) | Đối chứng |
| 4 | `demo_compact.py --fake --max-tool-output-tokens 1000000` | Log 7 000 dòng đi thẳng vào history: compact có kéo được về dưới limit không |
| 5 | Web UI, prompt mode, chỉ bật Compaction: cùng kịch bản, bấm Compact 2 lần liên tiếp, hỏi lại không đọc log, giao việc nhiều tool trong 1 turn | Hành vi thật trên giao diện |

#### 1.1. Tin nhắn dùng trong demo LLM thật (cách 2, 3)

Gửi lần lượt bởi `scripts/demo_compact.py` (giống nhau ở chế độ compaction và baseline):

1. "Test refresh token đang fail, điều tra giúp. Ràng buộc: giữ API backward compatible. Hãy chạy run_tests() rồi đọc auth.ts và session.ts."
2. "Thử tăng TTL token xem (gọi try_fix('increase_ttl'))."
3. "Thử retry khi refresh lỗi (gọi try_fix('retry_on_refresh_error'))."
4. *(không gửi tin nhắn)* compact: tự động, hoặc gọi `compact_now` nếu bước 3 chưa compact (như nút Compact).
5. "Tóm lại đang điều tra lỗi gì, đã thử gì, bước tiếp theo là gì? Trả lời từ những gì bạn đã biết, KHÔNG gọi lại tool đọc log."
6. "Làm bước tiếp theo đi."

#### 1.2. Thao tác trên Web UI (cách 5)

Chạy Web với `AGENT_CONTEXT_LIMIT=16000`, tool mode **Prompt**, chỉ bật **Compaction**. Gửi lần lượt:

| # | Tin nhắn / thao tác | Kỳ vọng |
|---|---|---|
| 1 | "Test refresh token đang fail, điều tra giúp. Ràng buộc: giữ API backward compatible. Đọc `data/demo_compact/auth.test.log` với max_lines=7000, rồi `auth.ts`, `session.ts` cùng thư mục. Tiếp tục đến khi tìm ra nguyên nhân." | Log bị archive (`[archived a_…]`), nhiều tool call trong 1 turn, Context không vượt 100% |
| 2 | "Thử tăng TTL lên 3600 xem." | Kết luận TTL không phải nguyên nhân |
| 3 | "Thử retry khi lỗi 401 xem." | Kết luận retry không được |
| 4 | Bấm **Compact** | `trước > sau`, event có `ratio`, `tokens_after_prune` |
| 5 | Bấm **Compact** lần nữa ngay | `skipped=True`, history giữ nguyên |
| 6 | "Tóm lại đang điều tra lỗi gì, đã thử gì, bước tiếp là gì? KHÔNG đọc lại log." | Đủ lỗi, TTL + retry, bước tiếp; không gọi tool |
| 7 | "Tiếp tục: đọc log quanh từng test fail và đối chiếu với session.ts, làm đến khi có đề xuất sửa." | Nhiều tool trong 1 turn, Context tự giảm khi vượt ngưỡng |
| 8 | "Đọc archive log từ dòng 0." | ≤ 100 dòng, có gợi ý `start_line` đọc tiếp |
| 9 | Xem tab **Checkpoint** | Không lặp mục, còn ràng buộc và 2 cách đã thử |

Số liệu lấy từ endpoint `GET /api/sessions/{id}/state` (history, `compactions`, `last_usage`, `checkpoint`).

Phiên Web trước khi sửa (bật memory + compaction + code mode, limit 32 000) dùng kịch bản tương tự nhưng đọc log với `max_lines=2000`, sau đó gửi "Tiếp tục" để agent tự làm; đó là phiên tạo ra 43 103 token và checkpoint lặp mục ở mục 3.

### 2. Kết quả

#### 2.1. Compaction so với truncate thô (cách 2, 3)

| | Compaction | Truncate thô |
|---|---:|---:|
| Prompt cao nhất | **6 164** | 778 526 |
| Tổng prompt cả session | **90 666** | 4 183 007 |
| Bước 5: test fail nêu được | **3/3** | 2/3 |
| Bước 5: cách đã thử nhớ được | **TTL + retry** | chỉ retry |
| Bước 5: ràng buộc backward compatible | **còn** | mất |
| Bước 5: gọi lại tool | không | không |
| Bước 6 | sửa đúng, **6997/6997 PASS** | không áp được bản sửa |

Các lần compact (compaction):

| Bước | reason | Trước → sau | Prompt lời gọi trước → sau |
|---|---|---|---|
| 2 | milestone | 1 550 → 607 | 4 157 → 3 193 |
| 4 | manual | 1 117 → 893 | 3 483 → 3 545 (đã thêm câu hỏi bước 5) |
| 6 | milestone | 3 454 → 2 509 | 6 164 → 5 130 |

`pruned=0` ở 2 lần đầu vì log đã bị archive ngay khi tool trả về (context chỉ còn ~1 250 ký tự + placeholder).

#### 2.2. Log lớn đi thẳng vào history (cách 4)

| Bước | reason | Trước → sau |
|---|---|---|
| 1 | auto_threshold | 141 053 → **709** |
| 6 | auto_threshold | 141 541 → **594** |

#### 2.3. Web UI (cách 5)

| reason | Trước → sau | Ghi chú |
|---|---|---|
| milestone | 2 804 → 1 404 | agent tự gọi `checkpoint()` |
| manual | 1 404 → 1 404 | `skipped=True`, history giữ nguyên |
| manual | 5 088 → 3 872 | |

Prompt cao nhất **7 852** (49% limit), tổng 66 282. Phiên Web trước khi sửa (limit 32 000) đã gửi 43 103 token, tổng 1 242 385, checkpoint 4 442 ký tự với mục lặp 2–4 lần. Checkpoint mới không lặp, giữ ràng buộc và cả hai cách đã thử.

#### 2.4. Checkpoint thực tế (lần 2, rút gọn)

```markdown
**Goal:** Điều tra và sửa lỗi refresh token test fail, đảm bảo giữ API backward compatible
**Current state:** Đã thử tăng TTL và retry khi gặp 401 nhưng đều thất bại
**Constraints:** - Giữ API backward compatible (mobile app v1 còn gọi refreshToken)
**Findings:** - 3 failed / 6997: test_refresh_concurrent (401), test_refresh_rotation_parallel
  (token overwritten), test_rotate_stale_token - SessionStore.rotate không kiểm tra s.refreshToken === oldToken
  - refreshToken() bị race condition khi nhiều request đọc cùng session
**Failed attempts:** - increase_ttl 900→3600 -> vẫn fail, lỗi không do hết hạn token
  - retry 3 lần khi 401 -> vẫn fail, retry dùng token đã bị rotate
**Files:** auth.ts, session.ts, auth.test.ts, session.test.ts
```

Lần 3 vẫn giữ TTL và retry, thêm `atomic_rotate` (sửa được 1/3 test): checkpoint được cập nhật, không làm lại từ đầu.

#### 2.5. Prompt cache

`cached_tokens = 0` ở cả 38 lời gọi, không đo được ảnh hưởng của compact tới prompt cache.

### 3. Lỗi tìm ra khi test và đã sửa

| Lỗi | Bằng chứng | Sửa |
|---|---|---|
| Một turn có nhiều tool call thì không compact được | Web: prompt 43 103 với limit 32 000; 3/7 lần compact làm tăng token | Chỉ bảo vệ 3 kết quả tool cuối; không giảm được thì `skipped` (PR #9) |
| Checkpoint lặp mục | 4 442 ký tự, mục lặp 2–4 lần | Lọc mục gần trùng, giới hạn số mục (PR #9) |
| Output khổng lồ trong 3 kết quả được bảo vệ không bị cắt | Cách 4: gửi ~141k với limit 16k | Kết quả được bảo vệ > 4 000 token vẫn bị archive → 709 |
| Đo token thấp ~2 lần vì bỏ qua schema tool | Web: ước lượng hiệu chỉnh 4 596, thật 9 375 | Tính cả schema tool; lệch còn ~1,5–26% |

### 4. Tiêu chí nghiệm thu

| Tiêu chí | Kết quả |
|---|---|
| Chạy được 4 trigger, `trước > sau` | Đạt (milestone, manual: thật; auto_threshold: cách 4 + unit test; auto_tool_output: unit test) |
| History hợp lệ, gửi được API thật | Đạt (native và prompt mode) |
| Checkpoint đủ 7 trường; bước 5 đúng lỗi, ≥ 2 cách thử, bước tiếp | Đạt |
| Ràng buộc backward compatible còn sau compact | Đạt |
| `read_archive` trả đúng raw output | Đạt |
| Compact lần 2 giữ `failed_attempts` lần 1 | Đạt |
| `pytest` pass | Đạt (124 passed) |

### 5. Hạn chế

- Model không phải lúc nào cũng dùng `read_archive(pattern="FAILED")`: trên Web chỉ đọc đoạn đầu nên checkpoint ghi 2/3 test fail.
- Lọc trùng theo độ giống chuỗi không bắt được hai câu cùng ý khác diễn đạt.
- Core chưa chặn request vượt `context_limit` trước khi gửi.

Nguồn: `demo_output/b1-compaction.*`, `b1-baseline.*`, `long-turn-bench.txt`; state của phiên Web qua endpoint `/state`. Lưu ý: 2 lỗi cuối ở mục 3 đã sửa nhưng **chưa commit** vào PR #9.


## 5. Challenge B2 — Reuse / Code Mode

Triển khai theo [spec B2](../docs/tasks/B2-codemode.md): model sinh code gọi helper xử lý log trong Docker, chỉ đưa kết quả tổng hợp vào context. Native baseline đọc toàn bộ log qua tool. `codemode/sandbox.py` cấu hình không mạng, filesystem/read-only mounts, user 1000, bỏ capabilities, timeout và giới hạn CPU/RAM/PID; helper giới hạn đường dẫn dưới `/data`.

Bảng dưới tổng hợp từ **báo cáo bàn giao có sẵn** [benchmark legacy](bench_codemode_ag-gemini-3.8-flash-high_full-legacy.md), dùng model `ag/gemini-3.8-flash-high`, 101.958 dòng log, seed 42. Đây không phải benchmark chạy lại ngày 27/10. Prompt là tổng usage qua các lượt; request bị provider từ chối có ước lượng riêng trong báo cáo nguồn.

| Câu hỏi | Native prompt token đã ghi nhận | Code Mode prompt token | Đúng theo bộ chấm cũ |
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

### 5.1. Đối chiếu triển khai B2 mới

`CodeModePlugin` đăng ký `run_code(code)`, lấy code từ Markdown fence nếu có, kiểm tra Docker/image/log_dir rồi gọi `run_python`. Mỗi call chạy tiến trình mới, không giữ biến. Chỉ có thư viện chuẩn Python; không pandas/numpy hay pip install. Baseline cung cấp `list_logs/read_log`, trả toàn bộ file vào context.

| Thành phần | Cấu hình/hành vi theo code hiện tại |
|---|---|
| Image | `python:3.13.5-slim-bookworm` |
| Cách ly | Không mạng, root filesystem chỉ đọc, user 1000:1000, cap-drop ALL, no-new-privileges |
| Mount | Log → `/data`, code tạm → `/work`, cả hai readonly; `/tmp` tmpfs 16 MB |
| Tài nguyên mặc định | RAM 256 MB, CPU 0,5, 64 PID, timeout 30 giây |
| Output | Stdout/stderr giới hạn 4.000 ký tự mỗi luồng, đánh dấu truncated; ngưỡng đọc cứng 2.000.000 byte mỗi luồng để dừng output flood |
| Lỗi vận hành | Trả ERROR khi Docker/image/log không sẵn sàng; trả timeout, exit code và stderr khi chạy lỗi |
| SDK | `list_files`, `read_file`, `grep`, `count` |

`grep` giới hạn mặc định 1.000 hit, có `.truncated`; muốn đếm đầy đủ phải dùng `count` hoặc duyệt file + Counter. Helper chặn `..`/symlink ra ngoài root và chốt root lúc import. **Container là ranh giới bảo mật**: code model vẫn có thể gọi `open()` trực tiếp, đọc file được phép của container như `/etc/hostname`. Không thể dùng kiểm thử helper để kết luận Python bị cấm đọc mọi file ngoài `/data`. Đổi DATA_ROOT trước import chỉ đổi phạm vi helper bên trong container. Timeout 5 giây trong demo là cấu hình riêng, khác mặc định 30 giây.

Ví dụ rút gọn theo code model của benchmark legacy (output chính xác của lượt đó đã nêu phía trên):

```python
import tools
from collections import Counter
counts = Counter()
for path in tools.list_files("**/*.log"):
    for line in tools.read_file(path).splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "ERROR":
            counts[parts[2]] += 1
print(dict(counts))
```

Raw log được xử lý trong container; chỉ kết quả tổng hợp được in về ở ví dụ này. Model vẫn có thể viết code in raw log, nên cần kiểm tra history sau chạy.

### 5.2. Trạng thái benchmark và cách tái hiện

[Báo cáo B2 mới](bench_codemode.md) xác định bảng 4 câu phía trên là **legacy tại `bec43b2`**, chưa qua bộ chấm/phân loại lỗi mới; ngày chạy gốc không được lưu. Nhận diện raw log cũ dựa vào độ dài, lỗi context chưa phân biệt model/gateway. Bốn dấu đúng là kết luận của bộ chấm cũ, chưa xác nhận lại theo tiêu chí mới.

`scripts/bench_codemode.py` hiện có scope `subset` khoảng 1.700 dòng và `full` khoảng 102.000 dòng; lưu Markdown/JSON theo model/tool_mode, không ghi đè model khác. Chấm top service phải đúng tên và số lượng; top mã lỗi phải đúng tập 3 mã, thứ tự và số lượng; pool exhausted phải đúng ngày/giờ/service; timeout đối chiếu request_id theo đáp án sinh log. Raw log được nhận diện bằng ít nhất 20 dòng khớp format trong tool result, hỗ trợ native và prompt mode.

Subset chỉ tính phần trăm tiết kiệm khi cả hai chế độ trả lời đúng. Full tách lỗi context model, payload 413/gateway và lỗi khác; usage chỉ gồm call thành công, request bị từ chối có ước lượng riêng và cận dưới tiết kiệm ghi rõ là ước lượng. `context_limit` cấu hình không phải chốt cứng chặn request.

Tại thời điểm bàn giao mới, endpoint LLM không hoạt động nên **chưa có benchmark model thật subset/full sau sửa bộ chấm**. Offline dùng model giả với Docker thật chỉ xác minh đường ống; lần UI thật một câu không thay benchmark bốn câu. Do đó chưa kết luận bản mới đạt đủ bốn câu hay đã đo tỷ lệ tiết kiệm thật trên hai đáp án cùng đúng.

Chạy từ `baitap/bt-tuan7` sau khi cấu hình provider và bật Docker:

```bash
docker build -t bt-tuan7-sandbox:latest codemode
python scripts/gen_logs.py --out data/logs --seed 42
python scripts/gen_logs.py --subset
python scripts/bench_codemode.py --scope subset
python scripts/bench_codemode.py --scope full
```

## 6. Đánh giá và giới hạn

Lần UI tích hợp đã lưu trước cập nhật B1/B2 mới có toàn suite với Docker: **120 passed, 1 skipped, 271 warnings trong 119,51 giây**, exit 0. Skip duy nhất test symlink do Windows thiếu quyền tạo symlink; các test Docker đã chạy. [Log pytest cuối](demo_output/ui-live-2026-10-27/pytest-final.txt) lưu phần kết quả cuối, không gồm toàn bộ dòng tiến độ trước đó. `tests/test_web.py` riêng đạt **33 passed**.

Diagnostic lịch sử: trước sửa test có 119 passed/1 failed/1 skipped do startup container vượt timeout test KeyError 3 giây. Người dùng đã cho phép sửa riêng test: output/lỗi thông thường dùng 15 giây, vòng lặp vô hạn giữ 3 giây; production không đổi. Test từng lỗi chạy riêng đạt 1 passed, sau đó toàn suite pass như trên.

Chrome headless đạt **33 kiểm tra browser fixture**, không có page errors: 17 Memory, 13 core/context/stream/cancelled, 3 light/dark/mobile. Có [ảnh fixture](ui-verification-2026-10-27.png) và [JSON fixture](demo_output/ui-verification-2026-10-27.json), tách khỏi [summary UI/model thật](demo_output/ui-live-2026-10-27/summary.json). UI/model thật core/A/B1/B2 và sáu thử nghiệm sandbox đã chạy; summary tích hợp passed không có nghĩa native baseline đúng. Xem [nghiệm thu UI](ui-task-verification.md).

`scripts/demo_all.py` lưu log và summary, ghi rõ script missing/stub thay vì xem là pass; exit 2 nghĩa còn phụ thuộc chưa có, exit 1 nghĩa lỗi/timeout. `reports/demo_output/` là bằng chứng trạng thái chạy, không tự thay thế bảng benchmark và ảnh thực nghiệm.

Hạn chế còn lại: B1 baseline của lượt UI/script lịch sử dừng bước 6 vì rate limit (khác lượt flash-low ở mục 4); B2 chưa chạy model thật sau sửa bộ chấm; chưa kiểm tra provider local, test symlink cần quyền Windows; lần UI B2 mới chỉ chạy câu service nhiều ERROR nhất, không thay benchmark cả bốn câu đã bàn giao. Người dùng đã cấp key và yêu cầu tạo `.env` được ignore, đồng thời cho phép sửa riêng timeout test sandbox; production core/plugin không đổi. Docker Desktop Linux đã chạy và image đã build. UI không có đăng nhập hoặc lưu session lâu dài. Core có tool đọc file trong thư mục làm việc; demo giới hạn localhost. Hướng mở rộng: sub-agent bọc thành tool, retrieval/vector memory, prompt cache (Challenge C), quản lý vòng đời session bền vững.

## 7. Phân công thực tế

| Người | Phần việc theo tài liệu | Tình trạng tích hợp |
|---|---|---|
| 1 | Core loop, client, config, hooks, registry, CLI | Core có sẵn trong repo |
| 2 | Persistent memory + demo | Plugin đã merge upstream; demo_memory.py đã bổ sung, có cả đường chạy trực tiếp và Web |
| 3 | Compaction + demo | Có bàn giao flash-low: 25 test B1, toàn suite 124 passed theo nguồn; tách khỏi UI lịch sử dừng 429 |
| 4 | Logs + Code Mode + sandbox + benchmark | Có benchmark legacy 4 câu và UI thật 1 câu; benchmark mới chưa chạy model thật subset/full |
| 5 | Web UI, API test, demo runner, README, báo cáo | Đã có ảnh/raw events UI thật core/A/B1/B2; Web 33 test pass |

Checklist và phần còn lại ở [demo-checklist.md](demo-checklist.md). Ảnh và raw data mới đủ minh chứng luồng UI A/B1/B2; vẫn ghi rõ lỗi test Docker và các giới hạn thực nghiệm thay vì đóng toàn bộ nghiệm thu như mọi tiêu chí đã pass.


Cập nhật script Người 2: `scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt. [Log và summary lịch sử](demo_output/a-direct-runner/summary.json) thuộc bàn giao ngày 22/10. Gói ZIP A lịch sử không thay thế cây mã và tài liệu tích hợp mới.

Nguồn tổng hợp: [task báo cáo](../docs/tasks/UI-demo-baocao.md), [bàn giao B1](ket-qua-test-B1.md), [B2 hiện tại](bench_codemode.md), [B2 legacy](bench_codemode_ag-gemini-3.8-flash-high_full-legacy.md), [UI đã lưu](ui-live-acceptance.md). Số 124 passed của B1 và 120 passed/1 skipped của UI thuộc hai trạng thái kiểm thử khác nhau, không cộng và không coi là kết quả chạy lại commit tích hợp.
