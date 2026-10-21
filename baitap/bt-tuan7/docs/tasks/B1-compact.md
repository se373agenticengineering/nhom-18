# B1 — Compaction (Người 3)

Nhánh `baitap/bt-tuan7-compact` · Thư mục `context/` · Hạn PR **24/10** · Đọc trước [00-quy-uoc-chung.md](00-quy-uoc-chung.md)

## 1. Mục tiêu (slide 20–26, 32–33)

Giữ context nhỏ gọn mà agent vẫn làm đúng việc: **session dài được compact**, sau đó agent **vẫn nhớ lỗi
đang điều tra, các cách đã thử, bước tiếp theo**. Compaction là *checkpoint*, không phải recap chat.

Nguyên tắc slide 23–24: **KEEP** quyết định thiết kế, lỗi chưa giải quyết, yêu cầu bắt buộc; **TRUNCATE**
output test dài còn vài dòng lỗi chính; **DROP** log trùng, thử nghiệm đã có kết luận, dữ liệu dễ tái tạo.

## 2. Phạm vi

Làm: đếm token, trigger tự động + thủ công, archive tool output, truncate, structured checkpoint bằng LLM,
dựng lại context, tool `read_archive` và `checkpoint`, script demo session dài, unit test.

Không làm: Web UI (chỉ phát event `compacted` + có `compact_now`), memory dài hạn (việc của A), Code Mode.

## 3. Thiết kế đã chốt

### Trigger

| Loại | Điều kiện | `reason` |
|---|---|---|
| Tự động – context | `count_tokens(history) > threshold × config.context_limit` (mặc định 0.7) | `auto_threshold` |
| Tự động – tool output | tổng token các message `role=tool` > `tool_output_budget` (mặc định 8000) | `auto_tool_output` |
| Milestone | agent gọi tool `checkpoint(note)` → compact ở cuối turn đó | `milestone` |
| Thủ công | `plugin.compact_now(agent)` — CLI `/compact`, nút Web UI | `manual` |

Kiểm tra trong `on_turn_end`. Ngoài ra `after_tool_call`: một output > `max_tool_output_tokens` (4000)
thì **ngay lập tức** archive bản đầy đủ và trả về bản truncate + placeholder (chặn bloat từ gốc).

### Pipeline compact (theo tầng, rẻ trước)

1. **Prune** (không LLM): mọi tool output > 500 token nằm ngoài `keep_recent_turns` (2) turn cuối → ghi vào
   `Archive`, thay content bằng placeholder:
   `[archived a_3f9c1e: run_tests, 7000 dòng ~52k tokens | 3 FAILED: test_refresh_concurrent... | read_archive("a_3f9c1e")]`
2. **Truncate**: output còn dài giữ dòng chứa `ERROR|FAIL|Exception|Traceback|assert` + 5 dòng đầu/cuối.
3. **Checkpoint** (1 lời gọi LLM, không tool): điền schema bên dưới từ history đã prune. Có checkpoint cũ thì
   đưa vào để cập nhật (incremental), không tóm tắt lại từ đầu. Thiếu `goal/current_state/next_action` → gọi lại tối đa 2 lần.
4. **Rebuild**: `[system gốc, system "## CHECKPOINT ...", *keep_recent_turns turn cuối nguyên vẹn]`.

**Bắt buộc**: không bao giờ tách `assistant` có `tool_calls` khỏi các message `role=tool` trả lời nó —
API sẽ báo lỗi. `split_turns` cắt theo message `role=user`.

### Schema checkpoint (slide 22)

```yaml
goal: Fix refresh-token race condition
current_state: handler implemented; test failing
constraints: [keep API backward compatible]
findings: [failure occurs during concurrent refresh]
failed_attempts: [increasing token TTL did not help]
files: [auth.ts, session.ts, auth.test.ts]
next_action: inspect locking around refresh
```

Prompt checkpoint phải nói rõ: giữ nguyên tên file, mã lỗi, tên test, con số; ghi cả cách đã thử **và kết quả**;
không bịa thông tin không có trong history.

### Tool

| Tool | Chữ ký | Ghi chú |
|---|---|---|
| `read_archive` | `(id: str, start_line: int = 0, max_lines: int = 200)` | đọc lại raw output đã archive |
| `checkpoint` | `(note: str)` | agent báo xong milestone → compact cuối turn |

## 4. File

| File | Việc |
|---|---|
| `context/archive.py` | `Archive`: lưu `data/archive/<session>/<id>.txt` + metadata |
| `context/compactor.py` | `Checkpoint`, `count_tokens`, `split_turns`, `prune_tool_outputs`, `truncate_output`, `make_checkpoint`, `rebuild` |
| `context/plugin.py` | `CompactionPlugin` |
| `scripts/demo_compact.py` | kịch bản session dài bên dưới |
| `tests/test_context.py` | unit test |

## 5. Kịch bản demo (slide 5, 19, 22)

Dùng log từ `scripts/gen_logs.py` (Người 4, có trước 22/10) hoặc tự tạo file test output giả trong `data/demo_compact/`
(một `auth.test.log` 7000 dòng có 3 test FAILED, `auth.ts`, `session.ts` nhỏ). Đặt `AGENT_CONTEXT_LIMIT` thấp
(vd 16000) để compact xảy ra sớm.

1. User: "Test refresh token đang fail, điều tra giúp. Ràng buộc: giữ API backward compatible."
2. Agent đọc file log lớn → `after_tool_call` archive + truncate. Lưu ý `read_file` có sẵn chỉ trả 200 dòng;
   script demo tự đăng ký thêm tool `run_tests()` trả **toàn bộ** log test để tạo bloat thật.
3. User (giả lập 2 lần thử): "Thử tăng TTL token xem" → agent kết luận không có tác dụng. "Thử retry khi refresh lỗi" → cũng không.
4. Compact tự động (hoặc `/compact`). In: token trước/sau, checkpoint Markdown.
5. User: "Tóm lại đang điều tra lỗi gì, đã thử gì, bước tiếp theo là gì?" → trả lời đúng cả 3 ý **mà không gọi lại tool đọc log**.
6. User: "Làm bước tiếp theo đi" → agent tiếp tục đúng hướng (vd xem locking quanh refresh), có thể `read_archive` nếu cần chi tiết.

Script cũng nên in phương án đối chứng: hỏi câu 5 ngay khi **truncate thô** (bỏ message cũ) để cho thấy agent quên.

## 6. Tiêu chí nghiệm thu

- [ ] Compact chạy được cả 4 trigger; event `compacted` có `tokens_before > tokens_after`.
- [ ] Sau compact, `agent.history` hợp lệ (gửi được lên API thật, không lỗi tool_call lẻ).
- [ ] Checkpoint đủ 7 trường; câu hỏi bước 5 được trả lời đúng lỗi, ≥ 2 cách đã thử, bước tiếp.
- [ ] Ràng buộc "backward compatible" còn sau compact.
- [ ] `read_archive` trả lại đúng raw output.
- [ ] Compact lần 2 cập nhật checkpoint cũ (không mất `failed_attempts` của lần 1).
- [ ] `python -m pytest -q` pass.

## 7. Test bắt buộc (FakeClient, không API)

1. `split_turns` giữ cặp assistant(tool_calls)+tool trong cùng turn.
2. `prune_tool_outputs` thay output cũ lớn bằng placeholder, giữ nguyên 2 turn cuối, nội dung khôi phục được qua `Archive.load`.
3. `truncate_output` giữ dòng FAIL/ERROR.
4. `make_checkpoint` với FakeClient trả JSON thiếu trường → gọi lại; JSON trong ```json fence vẫn parse được.
5. Plugin: history vượt ngưỡng → `on_turn_end` compact, phát event `compacted`.
6. Sau compact, các message `role=tool` đều có assistant `tool_calls` tương ứng đứng trước.

## 8. Số liệu cho báo cáo

- Bảng token: trước compact / sau prune / sau checkpoint+rebuild.
- Checkpoint Markdown thực tế.
- So sánh câu trả lời bước 5: có checkpoint vs truncate thô.
- (Liên hệ slide 43) Ghi chú: compact đổi prefix nên mất prompt cache — ghi `cached_tokens` trước/sau nếu provider trả.

## 9. Rủi ro

- Checkpoint LLM bịa/bỏ sót → prompt chặt, giữ nguyên turn gần nhất, có `read_archive` để khôi phục.
- Đếm token ước lượng lệch → ngưỡng 0.7 để dư; dùng `agent.last_usage.prompt_tokens` thật nếu có (không `estimated`).
- Compact giữa chừng khi đang chạy tool: chỉ compact ở `on_turn_end`, sau khi mọi tool của turn đã trả kết quả.

## 10. Prompt cho AI

```text
Bạn đang làm việc trong repo Python tại thư mục baitap/bt-tuan7. Nhiệm vụ: cài đặt Challenge B1 —
compaction context — dưới dạng plugin cho agent có sẵn.

Đọc trước, theo thứ tự:
1. docs/tasks/00-quy-uoc-chung.md
2. docs/tasks/B1-compact.md (spec chi tiết — làm đúng theo đây)
3. agent/loop.py (chú ý thứ tự gọi hook và format message native vs prompt mode), agent/hooks.py,
   agent/tools.py, agent/types.py, agent/llm_client.py (estimate_tokens), agent/factory.py
4. tests/test_loop.py (mẫu FakeClient)
5. Stub: context/archive.py, context/compactor.py, context/plugin.py

Yêu cầu:
- Cài đặt mọi hàm đang raise NotImplementedError trong context/. Giữ tên class, chữ ký, tên tool như stub/spec;
  muốn đổi thì dừng lại hỏi tôi.
- Chỉ sửa context/, tạo tests/test_context.py và scripts/demo_compact.py. KHÔNG sửa agent/ hay thư mục khác.
- Chỉ dùng stdlib + requirements.txt.
- Ràng buộc quan trọng nhất: sau mọi thao tác trên history, mỗi message role="tool" phải đứng sau assistant
  có tool_calls chứa đúng tool_call_id đó; không tách cặp này. Hỗ trợ cả tool_mode="prompt"
  (kết quả tool là message role="user" bắt đầu bằng "[Kết quả tool").
- Pipeline compact theo đúng 4 tầng ở mục 3 của spec; checkpoint là 1 lời gọi agent.client.chat(messages, [])
  trả JSON theo schema Checkpoint; parse chịu được ```json fence và text thừa; thiếu trường bắt buộc thì
  gọi lại tối đa 2 lần; có checkpoint cũ thì cập nhật thay vì làm lại.
- Plugin phát agent.emit("compacted", {...}) đúng các khóa trong 00-quy-uoc-chung.md, lưu agent.state["checkpoint"]
  và nối vào agent.state["compactions"].
- Viết tests/test_context.py phủ 6 mục "Test bắt buộc", dùng tmp_path và FakeClient, không gọi API.
- scripts/demo_compact.py: tự tạo dữ liệu giả trong data/demo_compact/ (log test 7000 dòng có 3 FAILED,
  vài file .ts nhỏ), chạy kịch bản 6 bước mục 5 bằng build_agent(Features(compaction=True)) với
  context_limit thấp (vd 16000). In: token mỗi turn, sự kiện compacted, checkpoint, câu trả lời bước 5.
  Thêm cờ --baseline chạy cùng kịch bản nhưng thay compact bằng truncate thô để so sánh.

Làm xong:
1. Chạy `python -m pytest -q` đến khi pass toàn bộ.
2. Tóm tắt: file đã sửa, quyết định thiết kế tự đưa ra, tiêu chí nào ở mục 6 chưa đạt/chưa kiểm chứng.
Không commit, không push.
```
