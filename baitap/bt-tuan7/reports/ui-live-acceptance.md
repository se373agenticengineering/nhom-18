# Nghiệm thu UI với model và Docker thật — 27/10/2026

Lần chạy này dùng Gemini `gemini-3.1-flash-lite`, tool mode `prompt`, UI trong browser → FastAPI/SSE → plugin thật. Docker Desktop Linux đã chạy và image sandbox đã build. Key do người dùng cung cấp chỉ lưu trong `.env` cục bộ được ignore, không xuất hiện trong tài liệu này. Model thử trước đó `gemini-2.5-flash` trả 404; lần collector khác gặp rate-limit 429, giữ diagnostic ở `previous-attempt.json`. Các lần lỗi không tính là lần đạt.

[Summary cuối](demo_output/ui-live-2026-10-27/summary.json) có `status=passed` cho tích hợp UI; [summary đo ban đầu](demo_output/ui-live-2026-10-27/original-measurement-summary.json) được giữ nguyên. Native baseline trả sai là kết quả đo độc lập, không được sửa câu trả lời để biến thành pass.

Kiểm thử cuối: **120 passed, 1 skipped, 271 warnings**, 119,51 giây, exit 0; Docker tests đã chạy. Skip duy nhất test symlink do quyền Windows. [Log pytest cuối](demo_output/ui-live-2026-10-27/pytest-final.txt) lưu kết quả cuối lệnh, không gồm toàn bộ dòng tiến độ trước đó. Ngoại lệ sửa timeout test được người dùng chấp thuận: output/lỗi thông thường 15 giây, vòng lặp vô hạn 3 giây, production không đổi. Web riêng 33 passed, browser fixture 33 checks.

## Core và memory

Core gọi tool, nhận result và final qua SSE: [JSON](demo_output/ui-live-2026-10-27/core.json), [ảnh](demo_output/ui-live-2026-10-27/core.png).

Memory chạy đủ 5 lượt kịch bản (4 session), đạt 16 kiểm tra cấu trúc: memory_write, injection session mới, JWT superseded có provenance, cookie active, cookie injection và memory_read lịch sử. [Summary](demo_output/ui-live-2026-10-27/memory-summary.json), [raw records](demo_output/ui-live-2026-10-27/memory-records.json). Các kiểm tra này chứng minh event/store/injection; đã đọc thêm câu trả lời: endpoint theo PostgreSQL/TypeScript/GET `/v1/users`/snake_case/JWT, middleware đọc `req.cookies.session_id`, lịch sử đúng JWT → cookie để dễ revoke. Phần xác thực session trong middleware vẫn là stub minh họa, chưa phải backend auth production hoàn chỉnh.

![Memory chốt quy ước, tool calls thật](demo_output/ui-live-2026-10-27/memory-step-1.png)

![Session mới có injected memory](demo_output/ui-live-2026-10-27/memory-step-2.png)

![JWT chuyển superseded, cookie active](demo_output/ui-live-2026-10-27/memory-step-3.png)

[Ảnh session cookie](demo_output/ui-live-2026-10-27/memory-step-4.png), [ảnh hỏi lịch sử](demo_output/ui-live-2026-10-27/memory-step-5.png).

## B1 compaction thật

Các token dưới do plugin ước lượng history, khác usage provider. [Toàn bộ compactions](demo_output/ui-live-2026-10-27/b1-compactions.json).

| Event | Trước | Sau | Pruned |
|---|---:|---:|---:|
| auto_threshold | 6.259 | 4.464 | 1 |
| manual | 4.594 | 4.617 | 0 |
| auto_threshold sau câu hỏi tiếp | 4.768 | 2.672 | 1 |

Lần manual tăng 23 token: checkpoint mới dài hơn, không còn output để prune. UI hiển thị đúng mức tăng này; không bảo đảm mọi compact đều giảm token. Các lần tự động cho thấy mức sụt trên biểu đồ.

Checkpoint thực giữ mục tiêu refresh-token race condition, backward compatible, hai cách đã thử TTL/retry và bước tiếp tìm mã nguồn để đặt lock/serialize refresh. [Recall JSON](demo_output/ui-live-2026-10-27/b1-recall.json) trả lời các ý đó mà không đọc lại log. Checkpoint cũng ghi log đã đọc chỉ thấy PASSED; không coi đó là xác nhận toàn bộ test log đều pass. Số token sau prune riêng biệt chưa có trong JSON này.

![Context trước compact](demo_output/ui-live-2026-10-27/b1-before-compact.png)

![Context sau compact có checkpoint](demo_output/ui-live-2026-10-27/b1-after-compact.png)

![Recall sau compact](demo_output/ui-live-2026-10-27/b1-recall.png)

## Đối chứng B1 với Gemini thật qua script

Đã chạy thêm demo gốc với/không compaction, cùng model `gemini-3.1-flash-lite`, adapter giao tiếp chỉ áp dụng lúc chạy; không sửa core/plugin/script. [Summary](demo_output/b1-live-comparison-2026-10-27/summary.json), [compaction JSON](demo_output/b1-live-comparison-2026-10-27/compaction.json), [baseline JSON](demo_output/b1-live-comparison-2026-10-27/baseline.json). Tool `try_fix` là tình huống mô phỏng vốn có trong demo, không thực sự sửa mã nguồn.

| Phương án | Lời gọi provider thành công | Tổng prompt | Completion | Recall bước 5 |
|---|---:|---:|---:|---|
| Compaction | 32 | 75.644 | 5.349 | Nhớ TTL và retry, không gọi tool đọc log |
| Truncate baseline | 16 | 1.570.439 | 2.053 | Nhớ retry, bỏ sót TTL |

Usage `estimated=false`. Hai lượt chạy riêng, model không tất định và số lần gọi khác nhau; không coi đây là throughput hoặc phép so sánh chi phí hoàn thành tương đương. Baseline bước 6 gặp **429**, hạn mức input 250.000 token/phút, nên không hoàn thành bước này; lỗi giữ nguyên trong raw JSON/log. `history_valid=true` cả hai chỉ xác nhận cấu trúc hội thoại, không chứng minh chất lượng câu trả lời.

Compaction milestone giảm token history ước lượng lần lượt **2.893 → 605**, **2.048 → 645**, **1.549 → 811**, **1.848 → 1.570**. Checkpoint thật giữ goal/current state/constraints/findings/failed attempts/files/next action, ví dụ: lỗi `SessionStore.rotate` không kiểm tra `oldToken`; TTL/retry không giải quyết; giữ backward compatible và chữ ký public; bước tiếp thêm kiểm tra stale token trong `session.ts`. Nội dung này là chẩn đoán/phương án từ demo, không khẳng định bug production đã được sửa.

## B2 Code Mode và native thật

Dữ liệu lần này: seed 42, 5 service, 7.660 dòng (1.500 dòng nền/service cộng sự cố), [đáp án](demo_output/ui-live-2026-10-27/log-answers.json): payments có **152 ERROR**. Đây là dữ liệu khác benchmark 101.958 dòng đã bàn giao.

| Chế độ | Tổng prompt | Completion | Cached | Đáp án | Đúng |
|---|---:|---:|---:|---|---|
| Code Mode | 1.808 | 173 | 0 | payments, 152 | Có |
| Native log tools | 423.832 | 655 | 0 | payments, 14 | Không |

Usage `estimated=false`. Không tính tỷ lệ tiết kiệm như phép so sánh cùng chất lượng vì native đếm sai. Kết quả minh họa lượng context và độ đúng của từng lần chạy, không thay cho benchmark nhiều lần/cả bốn câu. [Code Mode JSON](demo_output/ui-live-2026-10-27/b2-codemode.json), [native JSON](demo_output/ui-live-2026-10-27/b2-native_log_tools.json).

![run_code và output ngắn](demo_output/ui-live-2026-10-27/b2-codemode.png)

![Native log tools đưa log vào context](demo_output/ui-live-2026-10-27/b2-native_log_tools.png)

## Sandbox thực tế

[Raw kết quả sáu thử nghiệm](demo_output/ui-live-2026-10-27/sandbox-security.json):

| Thử nghiệm | Kết quả |
|---|---|
| Kết nối mạng | Network is unreachable |
| Ghi `/data/x` | Read-only file system |
| Helper đọc `../etc/passwd` | PermissionError đường dẫn không hợp lệ |
| Đọc `/etc/shadow` | Permission denied |
| Vòng lặp vô hạn | Timeout sau 5 giây |
| Cạn RAM | Exit 137, có thể hết bộ nhớ |

Các trường hợp trên đã chạy trong Docker thật; không suy rộng thành bảo đảm chặn mọi cách đọc filesystem container. Summary xác nhận không page errors và key không xuất hiện trong server log. Provider local chưa được kiểm chứng; việc đạt tích hợp UI không khẳng định native baseline đúng hoặc chất lượng tổng quát của model.

## Chạy lại collector

Collector opt-in `web/tests/live_acceptance.py` không được pytest tự chạy. Cần `.env` với provider hợp lệ, Docker/image sandbox và Google Chrome đã cài. Playwright chỉ phục vụ thu bằng chứng, không là dependency runtime của Web; UI vẫn không có frontend build step.

```powershell
python -m pip install playwright
python web/tests/live_acceptance.py --out reports/demo_output/ui-live-rerun
python web/tests/live_acceptance.py --out reports/demo_output/ui-live-rerun --resume
```

`--resume` giữ bằng chứng core/Memory thành công của cùng model từ lần trước, rồi chạy tiếp B1/B2; không coi tất cả ảnh/records là cùng một phiên server liên tục. Server và dữ liệu được tạo trong thư mục tạm, không xóa kho memory làm việc. Dùng đường dẫn mới khi chạy lại để giữ evidence ngày 27/10. Native correctness là phép đo riêng; summary tích hợp giữ phân loại đó và bản đo trước trong `original-measurement-summary.json`, không thay đổi provider responses.

Server demo hiện được mở riêng tại **http://127.0.0.1:8771** từ thư mục dự án; chọn **Prompt**, để trống URL/key/model để dùng `.env`. Cổng 8000 đang có tiến trình khác và không bị thay đổi. Server này dùng kho dữ liệu làm việc của dự án; collector bên trên vẫn tạo dữ liệu tạm riêng.

`data/logs` của server demo đã được chuẩn bị khi chưa có log: 7.660 dòng, seed 42, đáp án payments = 152 ERROR; memory hiện có được giữ nguyên. Tất cả checkbox plugin có thể thử ngay. Dữ liệu này khác bộ benchmark bàn giao 101.958 dòng.
