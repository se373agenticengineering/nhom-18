# A — Persistent memory (Người 2)

Nhánh `baitap/bt-tuan7-memory` · Thư mục `memory/` · Hạn PR **24/10** · Đọc trước [00-quy-uoc-chung.md](00-quy-uoc-chung.md)

## 1. Mục tiêu (slide 14–15)

Agent nhớ quy ước dự án qua nhiều session và cập nhật khi quy ước đổi. Phải chứng minh:
1. Session mới vẫn dùng đúng quy ước đã thống nhất.
2. Quy ước đổi thì các session sau dùng quy ước mới.

Theo slide 12, khi quy ước đổi: **đánh dấu bản cũ đã bị thay thế, lưu nguồn và thời điểm** — không xóa,
không giữ song song như cùng hiệu lực. Kiểm chứng bằng cách **in ra phần memory đã inject vào context**.

## 2. Phạm vi

Làm: SQLite store, Markdown view, 4 memory tool, inject index lúc mở session, extractor cuối session,
script demo 3 session, unit test.

Không làm: vector search, UI (Người 5 làm panel, chỉ cần phát event), compaction.

## 3. Thiết kế đã chốt

```
             ┌─ agent gọi tool ──── memory_write / memory_supersede ─┐
 hội thoại ──┤                                                         ├──► SQLite (nguồn chính)
             └─ cuối session ───── extractor (1 lời gọi LLM) ─────────┘          │
                                                                                 ▼ render
 session mới ◄── inject MEMORY.md (index ngắn) vào system ◄──────── MEMORY.md + memory/<topic>.md
             └── memory_read(topic) khi cần chi tiết (progressive disclosure)
```

- **SQLite** (`memory/store.py`, schema đã có trong stub): mỗi quy ước là `(topic, key, value)`.
  Tại một thời điểm mỗi `(topic, key)` có **tối đa 1 bản `active`**.
- **Supersede**: tạo bản mới `active`, bản cũ chuyển `superseded`, `superseded_by = id mới`, ghi `reason`,
  `source`, `session_id`, `created_at`.
- **Khử trùng**: `add` cùng `(topic, key, value)` với bản active → không tạo mới. `add` cùng `(topic, key)`
  khác value → tự chuyển thành `supersede` (reason: "updated").
- **Markdown** chỉ là view sinh ra (`memory/render.py`), không sửa tay. `MEMORY.md` ≤ 2000 ký tự, chỉ chứa bản active.
- **Ai ghi**: agent (`source='agent'`) và extractor cuối session (`source='extractor'`).
- **Khi nào nạp**: index luôn inject lúc `on_session_start`; chi tiết topic nạp khi agent gọi `memory_read`.

### Tool cho agent

| Tool | Chữ ký | Trả về |
|---|---|---|
| `memory_write` | `(topic: str, key: str, value: str)` | `"saved #12 stack.database = PostgreSQL"` hoặc `"unchanged #12"` hoặc `"superseded #7 -> #12"` |
| `memory_supersede` | `(old_id: int, value: str, reason: str)` | `"superseded #7 -> #12"`; id không tồn tại/đã superseded → `ERROR: ...` |
| `memory_search` | `(query: str)` | danh sách active khớp: `#id topic.key = value` |
| `memory_read` | `(topic: str)` | `render_topic(topic)` (gồm cả lịch sử superseded) |

### Ví dụ MEMORY.md

```markdown
# MEMORY (quy ước dự án đang hiệu lực)
- stack: database=PostgreSQL; language=TypeScript
- api: style=REST; naming=snake_case cho JSON field; versioning=/v1 prefix
- auth: method=session cookie (thay JWT từ 2026-10-23)  → memory_read("auth")
```

### Ví dụ memory/auth.md

```markdown
# auth
## Đang hiệu lực
- method: session cookie — #12, agent, session 9f2c, 2026-10-23 14:02
## Đã thay thế
- method: JWT — #7, superseded by #12, lý do: "chuyển sang session cookie để dễ revoke", session 1a7b, 2026-10-22 09:15
```

## 4. File

| File | Việc |
|---|---|
| `memory/store.py` | cài đặt `MemoryStore` (dùng `sqlite3` stdlib, tạo thư mục cha nếu chưa có) |
| `memory/render.py` | `render_index`, `render_topic`, `export` |
| `memory/extractor.py` | `extract_ops`, `apply_ops` |
| `memory/plugin.py` | `MemoryPlugin`: `tools`, `on_session_start`, `on_session_end` |
| `scripts/demo_memory.py` | kịch bản 3 session bên dưới, in memory injected mỗi session |
| `tests/test_memory.py` | unit test với `tmp_path` + `FakeClient` |

## 5. Kịch bản demo (slide 5 + 12)

Mỗi session là **một `Agent` mới** (history rỗng), dùng chung `data/memory.db`.

| Session | User nói | Kỳ vọng |
|---|---|---|
| 1 | "Dự án dùng PostgreSQL, TypeScript. API REST, JSON field snake_case, prefix /v1. Auth dùng JWT." | Agent gọi `memory_write` cho từng quy ước |
| 2 | "Viết endpoint lấy danh sách user, kèm schema bảng." | In `memory_injected` có Postgres/TS/snake_case/JWT; code trả lời dùng đúng các quy ước (không cần nhắc lại) |
| 3 | "Đổi auth sang session cookie để dễ revoke." | Agent gọi `memory_search("auth")` rồi `memory_supersede` |
| 4 | "Viết middleware kiểm tra đăng nhập." | Injected memory ghi session cookie, **không** còn JWT ở trạng thái active; câu trả lời dùng cookie |
| 4b | "Trước đây auth dùng gì, vì sao đổi?" | Agent gọi `memory_read("auth")` và trả lời JWT + lý do |

Script in ra sau mỗi session: memory injected, tool calls, bảng `memories` hiện tại.

## 6. Tiêu chí nghiệm thu

- [ ] Session mới (Agent mới) có quy ước trong system prompt; `agent.state['memory_injected']` đúng bằng text đã nối vào.
- [ ] Event `memory_injected` xuất hiện đầu tiên trong `run_iter` của session.
- [ ] Đổi JWT → cookie: bản JWT `superseded`, có `superseded_by`, `reason`, `source`, `created_at`; chỉ 1 bản active cho `auth.method`.
- [ ] `MEMORY.md` không chứa JWT như quy ước hiện hành; `memory/auth.md` có lịch sử.
- [ ] Extractor: nếu agent quên gọi tool, session kết thúc vẫn trích được quy ước (test bằng FakeClient trả JSON ops).
- [ ] Extractor trả JSON hỏng → không crash, không ghi gì.
- [ ] Ghi trùng không tạo bản ghi mới.
- [ ] `scripts/demo_memory.py` chạy được với model thật, log đủ 5 bước.
- [ ] `python -m pytest -q` pass.

## 7. Test bắt buộc (FakeClient, không API)

1. `add` → `active`; `add` cùng value → không tạo mới; `add` khác value → supersede.
2. `supersede` id sai / đã superseded → lỗi rõ ràng.
3. `render_index` không có bản superseded, ≤ 2000 ký tự.
4. Plugin: Agent mới với store đã có dữ liệu → `history[0]` chứa index.
5. FakeClient gọi `memory_write` → bản ghi có `source='agent'`, `session_id` đúng.
6. `on_session_end` với FakeClient trả `{"ops": [...]}` → bản ghi `source='extractor'`.

## 8. Số liệu cho báo cáo

- Ảnh/log memory injected ở session 2 và 4.
- Bảng `memories` sau session 3 (thấy JWT superseded).
- Kích thước index (ký tự/token) so với tổng memory — minh họa progressive disclosure.

## 9. Rủi ro

- Model nhỏ hay quên gọi tool → extractor là lưới an toàn; ghi rõ trong system prompt.
- Model bịa `old_id` → `memory_supersede` phải kiểm tra id tồn tại và đang active.
- Đặt `topic/key` không nhất quán (`auth` vs `authentication`) → extractor nhận danh sách memory hiện có để dùng lại key; có thể chuẩn hóa lowercase.

## 10. Prompt cho AI

```text
Bạn đang làm việc trong repo Python tại thư mục baitap/bt-tuan7. Nhiệm vụ: cài đặt Challenge A —
persistent memory — dưới dạng plugin cho agent có sẵn.

Đọc trước, theo thứ tự:
1. docs/tasks/00-quy-uoc-chung.md (quy ước chung, interface core, event)
2. docs/tasks/A-memory.md (spec chi tiết của bạn — làm đúng theo đây)
3. agent/loop.py, agent/hooks.py, agent/tools.py, agent/types.py, agent/llm_client.py, agent/factory.py
4. tests/test_loop.py (mẫu FakeClient)
5. Các stub: memory/store.py, memory/render.py, memory/extractor.py, memory/plugin.py

Yêu cầu:
- Cài đặt toàn bộ các hàm đang raise NotImplementedError trong memory/. Giữ nguyên tên class, chữ ký
  hàm và tên tool như stub/spec. Nếu bắt buộc phải đổi, dừng lại và giải thích cho tôi trước.
- Chỉ sửa trong memory/, tạo tests/test_memory.py và scripts/demo_memory.py. KHÔNG sửa agent/ hay thư mục khác.
- Chỉ dùng stdlib (sqlite3, json, dataclasses, pathlib) + những gì đã có trong requirements.txt.
- Tool trả chuỗi ngắn, dễ đọc cho LLM; lỗi input trả "ERROR: ..." thay vì raise.
- Parse JSON từ LLM phải chịu được: có ```json fence, có text thừa trước/sau, JSON hỏng (→ []).
- Plugin phát agent.emit("memory_injected", {"text": ...}) và agent.emit("memory_extracted", {"ops": [...]}).
- Viết tests/test_memory.py phủ đủ 6 mục ở "Test bắt buộc" của spec, dùng tmp_path và FakeClient,
  không gọi API thật.
- scripts/demo_memory.py: chạy kịch bản 5 bước ở mục 5 của spec bằng agent.factory.build_agent với
  Features(memory=True), mỗi session một Agent mới, dùng DB tạm (tham số --db, mặc định data/demo_memory.db,
  xóa khi có cờ --reset). In rõ ràng: memory injected, tool calls, bảng memories sau mỗi session.

Làm xong:
1. Chạy `python -m pytest -q` và sửa đến khi pass toàn bộ (kể cả test cũ).
2. Tóm tắt cho tôi: file đã sửa, quyết định thiết kế bạn tự đưa ra, điểm nào trong tiêu chí nghiệm thu
   (mục 6) chưa đạt hoặc chưa kiểm chứng được (ví dụ cần model thật).
Không commit, không push — tôi sẽ tự review.
```
