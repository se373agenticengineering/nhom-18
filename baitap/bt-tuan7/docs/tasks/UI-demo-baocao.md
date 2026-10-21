# UI — Web UI, demo và báo cáo (Người 5)

Nhánh `baitap/bt-tuan7-web` · Thư mục `web/`, `scripts/demo_*.py` (phần ghép), `reports/`, `README.md`
· Hạn: backend + UI chạy với core **24/10**, ghép đủ plugin **25/10**, báo cáo **27/10**
· Đọc trước [00-quy-uoc-chung.md](00-quy-uoc-chung.md)

## 1. Mục tiêu

Một Web UI để **demo trực quan** cả A, B1, B2: thấy loop chạy (tool calls), thấy memory đã inject, thấy token
tăng/giảm và lúc compact. Tổng hợp README và báo cáo nộp ngày 28/10.

UI xây trên core ngay từ đầu, plugin nào chưa xong thì tắt checkbox tương ứng (`build_agent` import trễ).

## 2. Phạm vi

Làm: FastAPI backend + SSE, frontend HTML/JS thuần (không build step), script demo end-to-end,
README cuối, báo cáo.

Không làm: logic memory/compact/sandbox (chỉ gọi qua plugin), đăng nhập, lưu session lâu dài (RAM là đủ).

## 3. Thiết kế đã chốt

### 3.1 Backend (`web/app.py`) — API đã ghi trong docstring stub

| Method | Path | Ghi chú |
|---|---|---|
| POST | `/api/sessions` | body `{base_url, api_key, model, tool_mode, features: {memory, compaction, codemode, native_log_tools}}` → `{session_id}`; dùng `AgentConfig.from_env().with_(...)` + `build_agent` |
| POST | `/api/sessions/{id}/chat` | body `{message}` → `text/event-stream`; mỗi `Event` → `data: {"type":..., "data":...}\n\n` |
| POST | `/api/sessions/{id}/compact` | `find_plugin(agent, "CompactionPlugin").compact_now(agent)`; chưa bật → 400 |
| POST | `/api/sessions/{id}/end` | `agent.end_session()`, trả các event phát ra (memory_extracted) |
| GET | `/api/sessions/{id}/state` | history, usage, `memory_injected`, `compactions`, `checkpoint` |
| GET | `/api/memory` | đọc trực tiếp `data/memory.db` qua `MemoryStore` (active + superseded) |
| GET | `/` | `web/static/index.html` |

- `run_iter` là generator đồng bộ, gọi API chặn → chạy trong threadpool (`iterate_in_threadpool`).
- Một session chỉ xử lý 1 request chat tại một thời điểm (lock), request thứ hai → 409.
- **API key**: chỉ giữ trong RAM server, không trả lại client, không log, không lưu file. Ô nhập dạng password.
- Event có object không JSON được → `default=str`.

### 3.2 Frontend (`web/static/index.html`, `app.js`, `style.css`)

```
┌ Cấu hình ─────────────────────────────────────────────────────────────┐
│ URL [..........] KEY [*****] MODEL [.....] mode (native|prompt)        │
│ ☑ memory ☑ compaction ☐ codemode ☐ native_log_tools   [Session mới]   │
├ Chat ───────────────────────────┬ Panel bên phải (tab) ───────────────┤
│ user / assistant bubbles        │ [Tool calls] từng call: tên, args,   │
│ tool call hiện inline thu gọn   │   result (thu gọn, mở rộng được)     │
│                                 │ [Memory] text memory_injected +      │
│                                 │   bảng /api/memory (superseded mờ)   │
│                                 │ [Context] checkpoint mới nhất,       │
│                                 │   lịch sử compacted                  │
├─────────────────────────────────┴──────────────────────────────────────┤
│ Token: prompt 12.3k · completion 1.1k · cached 8k · context 38% ▓▓▓░░  │
│ [Compact] [Kết thúc session]  [ô nhập] [Gửi]                           │
└────────────────────────────────────────────────────────────────────────┘
```

- Thanh context = `last_usage.prompt_tokens / context_limit`; đổi màu khi > 70%. Có biểu đồ nhỏ token theo turn
  (vẽ canvas/SVG tay, không cần thư viện) — sụt xuống khi compact là hình ảnh demo rõ nhất.
- Đọc SSE bằng `fetch` + `ReadableStream` (vì là POST, `EventSource` chỉ hỗ trợ GET).
- Hiển thị `estimated` khi provider không trả usage.

### 3.3 Script demo và báo cáo

- `scripts/demo_all.py`: chạy lần lượt `demo_memory.py`, `demo_compact.py`, `bench_codemode.py` (của Người 2/3/4),
  gom output vào `reports/demo_output/`.
- `reports/bao-cao.md` dàn ý:
  1. Giới thiệu bài toán (3 problem: Remember, Manage, Reuse — slide 3)
  2. Kiến trúc: agent loop tự viết, hooks/plugin, đa provider (sơ đồ)
  3. Challenge A: thiết kế, kịch bản, kết quả (ảnh memory injected, bảng memories), hạn chế
  4. Challenge B1: trigger, pipeline, checkpoint thực tế, bảng token, so sánh baseline
  5. Challenge B2: sandbox, bảng benchmark, demo bảo mật
  6. Đánh giá: điều làm được, chưa làm được, hướng mở rộng (sub-agent, vector memory, prompt cache — Challenge C)
  7. Phân công thực tế
- README cuối: cách cài, cấu hình provider, chạy CLI/Web/demo/test, cấu trúc thư mục, link báo cáo.

## 4. File

| File | Việc |
|---|---|
| `web/app.py` | backend |
| `web/static/index.html`, `app.js`, `style.css` | frontend |
| `scripts/demo_all.py` | chạy toàn bộ demo |
| `tests/test_web.py` | test API bằng `fastapi.testclient` + FakeClient |
| `reports/bao-cao.md`, `README.md` | tài liệu |

## 5. Kịch bản demo trên UI (quay video/ảnh cho báo cáo)

1. Nhập provider, bật memory → session 1 chốt quy ước (thấy tool `memory_write` ở panel Tool calls).
2. Kết thúc, session mới → tab Memory hiện text injected; hỏi viết endpoint → đúng quy ước.
3. Đổi JWT → cookie → tab Memory: JWT mờ (superseded).
4. Bật compaction, `context_limit` thấp → đọc log lớn vài lần → biểu đồ token tăng → bấm Compact (hoặc tự động) → sụt; tab Context hiện checkpoint; hỏi "đang làm gì" → đúng.
5. Bật codemode → hỏi câu benchmark → panel Tool calls thấy code `run_code` + output ngắn; so sánh với session native_log_tools.

## 6. Tiêu chí nghiệm thu

- [ ] `uvicorn web.app:app` chạy; tạo session với core (không plugin) chat được, thấy tool calls stream theo thời gian thực.
- [ ] Bật/tắt từng plugin; plugin chưa cài đặt xong → báo lỗi rõ ràng khi tạo session, server không chết.
- [ ] Thanh token + biểu đồ cập nhật mỗi `llm_response`; compact làm sụt.
- [ ] Tab Memory / Context hiện đúng event `memory_injected`, `compacted`.
- [ ] API key không xuất hiện trong response, log server hay file.
- [ ] Chạy được 5 bước kịch bản demo với model thật; ảnh chụp đưa vào báo cáo.
- [ ] `tests/test_web.py` pass (FakeClient, không API).
- [ ] README + báo cáo hoàn chỉnh trước 27/10 tối.

## 7. Test bắt buộc

1. `POST /api/sessions` → id; `POST /chat` stream đủ chuỗi event tới `final` (monkeypatch client của agent bằng FakeClient).
2. `/state` không chứa `api_key`.
3. `/compact` khi chưa bật compaction → 400.
4. Hai request chat đồng thời cùng session → 409.

## 8. Rủi ro

- Phụ thuộc 3 plugin → làm UI với core trước, mock event `memory_injected`/`compacted` để dựng panel sớm.
- SSE bị buffer → header `Cache-Control: no-cache`, `X-Accel-Buffering: no`; flush từng event.
- Báo cáo dồn cuối → nhắc Người 2/3/4 gửi số liệu và ảnh ngay khi PR merge (25–26/10).

## 9. Prompt cho AI

```text
Bạn đang làm việc trong repo Python tại thư mục baitap/bt-tuan7. Nhiệm vụ: xây Web UI (FastAPI + SSE,
frontend HTML/JS thuần) để demo agent và các plugin memory / compaction / codemode.

Đọc trước, theo thứ tự:
1. docs/tasks/00-quy-uoc-chung.md (đặc biệt bảng event)
2. docs/tasks/UI-demo-baocao.md (spec chi tiết — làm đúng theo đây)
3. agent/loop.py (run_iter, Event, emit), agent/config.py (AgentConfig.with_), agent/factory.py
   (build_agent, Features, find_plugin), agent/types.py
4. Stub web/app.py (danh sách API), và các stub plugin memory/plugin.py, context/plugin.py,
   codemode/plugin.py để biết event/method sẽ có (chúng có thể chưa cài đặt xong).
5. tests/test_loop.py (mẫu FakeClient)

Yêu cầu:
- Backend web/app.py đúng các endpoint ở mục 3.1. Session giữ trong dict RAM, lock mỗi session (409 khi bận).
  Stream run_iter qua threadpool, mỗi Event là `data: <json>\n\n`. Lỗi tạo plugin (NotImplementedError,
  ImportError...) → 400 với thông báo rõ ràng, server không chết.
- API key: không trả lại client, không log, không ghi file.
- Frontend trong web/static/ (index.html, app.js, style.css), không framework, không build step, layout
  như mục 3.2: form cấu hình, chat, panel tab Tool calls / Memory / Context, thanh token + biểu đồ
  prompt_tokens theo turn (vẽ SVG/canvas tay), nút Compact và Kết thúc session. Đọc SSE bằng fetch +
  ReadableStream. Hỗ trợ light/dark theo prefers-color-scheme.
- Thêm fastapi, uvicorn, httpx (cho TestClient) vào requirements.txt nếu thiếu.
- Chỉ sửa web/, requirements.txt, tạo tests/test_web.py. KHÔNG sửa agent/, memory/, context/, codemode/.
- tests/test_web.py phủ 4 mục "Test bắt buộc"; thay agent.client bằng FakeClient, không gọi API thật.

Làm xong:
1. Chạy `python -m pytest -q` đến khi pass toàn bộ.
2. Chạy thử `uvicorn web.app:app` và mô tả cách mở/thử.
3. Tóm tắt: file đã sửa, quyết định tự đưa ra, tiêu chí mục 6 chưa đạt.
Không commit, không push.

(Phần báo cáo/README làm sau khi các PR khác merge: dùng prompt riêng, đưa AI đọc
 docs/tasks/*.md + reports/demo_output/ + code để viết reports/bao-cao.md theo dàn ý mục 3.3.)
```
