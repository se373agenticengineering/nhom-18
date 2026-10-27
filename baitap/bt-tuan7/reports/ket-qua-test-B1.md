# Challenge B1 — Compaction: kết quả kiểm thử

Gửi Người 5 để đưa vào mục 4 của `reports/bao-cao.md`. Model `ag/gemini-3.8-flash-low`, `context_limit=16000`. `prompt` là số **thật** của provider; `trước/sau` của compact là **ước lượng** (~4 ký tự/token, chỉ đếm history).

## 1. Cách test

| # | Cách test | Mục đích |
|---|---|---|
| 1 | `python -m pytest -q` (25 test B1, FakeClient, không gọi API) | 6 mục "Test bắt buộc" của spec + turn dài, output lớn, lỗi LLM, prompt mode |
| 2 | `scripts/demo_compact.py` với LLM thật, 6 bước theo spec mục 5: điều tra lỗi refresh token với log 7 000 dòng (3 test FAILED) → thử tăng TTL → thử retry → compact → hỏi "đã thử gì, bước tiếp?" (cấm đọc lại log) → "làm bước tiếp" | Checkpoint có giữ đủ thông tin không |
| 3 | Cùng kịch bản với `--baseline` (truncate thô: chỉ giữ system + turn cuối) | Đối chứng |
| 4 | `demo_compact.py --fake --max-tool-output-tokens 1000000` | Log 7 000 dòng đi thẳng vào history: compact có kéo được về dưới limit không |
| 5 | Web UI, prompt mode, chỉ bật Compaction: cùng kịch bản, bấm Compact 2 lần liên tiếp, hỏi lại không đọc log, giao việc nhiều tool trong 1 turn | Hành vi thật trên giao diện |

### 1.1. Tin nhắn dùng trong demo LLM thật (cách 2, 3)

Gửi lần lượt bởi `scripts/demo_compact.py` (giống nhau ở chế độ compaction và baseline):

1. "Test refresh token đang fail, điều tra giúp. Ràng buộc: giữ API backward compatible. Hãy chạy run_tests() rồi đọc auth.ts và session.ts."
2. "Thử tăng TTL token xem (gọi try_fix('increase_ttl'))."
3. "Thử retry khi refresh lỗi (gọi try_fix('retry_on_refresh_error'))."
4. *(không gửi tin nhắn)* compact: tự động, hoặc gọi `compact_now` nếu bước 3 chưa compact (như nút Compact).
5. "Tóm lại đang điều tra lỗi gì, đã thử gì, bước tiếp theo là gì? Trả lời từ những gì bạn đã biết, KHÔNG gọi lại tool đọc log."
6. "Làm bước tiếp theo đi."

### 1.2. Thao tác trên Web UI (cách 5)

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

## 2. Kết quả

### 2.1. Compaction so với truncate thô (cách 2, 3)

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

### 2.2. Log lớn đi thẳng vào history (cách 4)

| Bước | reason | Trước → sau |
|---|---|---|
| 1 | auto_threshold | 141 053 → **709** |
| 6 | auto_threshold | 141 541 → **594** |

### 2.3. Web UI (cách 5)

| reason | Trước → sau | Ghi chú |
|---|---|---|
| milestone | 2 804 → 1 404 | agent tự gọi `checkpoint()` |
| manual | 1 404 → 1 404 | `skipped=True`, history giữ nguyên |
| manual | 5 088 → 3 872 | |

Prompt cao nhất **7 852** (49% limit), tổng 66 282. Phiên Web trước khi sửa (limit 32 000) đã gửi 43 103 token, tổng 1 242 385, checkpoint 4 442 ký tự với mục lặp 2–4 lần. Checkpoint mới không lặp, giữ ràng buộc và cả hai cách đã thử.

### 2.4. Checkpoint thực tế (lần 2, rút gọn)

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

### 2.5. Prompt cache

`cached_tokens = 0` ở cả 38 lời gọi, không đo được ảnh hưởng của compact tới prompt cache.

## 3. Lỗi tìm ra khi test và đã sửa

| Lỗi | Bằng chứng | Sửa |
|---|---|---|
| Một turn có nhiều tool call thì không compact được | Web: prompt 43 103 với limit 32 000; 3/7 lần compact làm tăng token | Chỉ bảo vệ 3 kết quả tool cuối; không giảm được thì `skipped` (PR #9) |
| Checkpoint lặp mục | 4 442 ký tự, mục lặp 2–4 lần | Lọc mục gần trùng, giới hạn số mục (PR #9) |
| Output khổng lồ trong 3 kết quả được bảo vệ không bị cắt | Cách 4: gửi ~141k với limit 16k | Kết quả được bảo vệ > 4 000 token vẫn bị archive → 709 |
| Đo token thấp ~2 lần vì bỏ qua schema tool | Web: ước lượng hiệu chỉnh 4 596, thật 9 375 | Tính cả schema tool; lệch còn ~1,5–26% |

## 4. Tiêu chí nghiệm thu

| Tiêu chí | Kết quả |
|---|---|
| Chạy được 4 trigger, `trước > sau` | Đạt (milestone, manual: thật; auto_threshold: cách 4 + unit test; auto_tool_output: unit test) |
| History hợp lệ, gửi được API thật | Đạt (native và prompt mode) |
| Checkpoint đủ 7 trường; bước 5 đúng lỗi, ≥ 2 cách thử, bước tiếp | Đạt |
| Ràng buộc backward compatible còn sau compact | Đạt |
| `read_archive` trả đúng raw output | Đạt |
| Compact lần 2 giữ `failed_attempts` lần 1 | Đạt |
| `pytest` pass | Đạt (124 passed) |

## 5. Hạn chế

- Model không phải lúc nào cũng dùng `read_archive(pattern="FAILED")`: trên Web chỉ đọc đoạn đầu nên checkpoint ghi 2/3 test fail.
- Lọc trùng theo độ giống chuỗi không bắt được hai câu cùng ý khác diễn đạt.
- Core chưa chặn request vượt `context_limit` trước khi gửi.

Nguồn: `demo_output/b1-compaction.*`, `b1-baseline.*`, `long-turn-bench.txt`; state của phiên Web qua endpoint `/state`. Lưu ý: 2 lỗi cuối ở mục 3 đã sửa nhưng **chưa commit** vào PR #9.
