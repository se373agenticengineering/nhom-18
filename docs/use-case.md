# Danh mục Use Case và công việc chi tiết — Business Ops Agent (Cà phê Gỗ Mộc)

> **Đề tài 07 (SE373 — Nhóm 18).** Rubric v3: 1,5đ/UC, trần Phần II 7,5đ; Phần mềm ≤ 2,5đ; phải phủ đủ `K1–K8`.
> **Trạng thái:** 6 UC đã chốt (`UC-01`, `UC-02`, `UC-03`, `UC-04`, `UC-06`, `UC-09`, dư 1 UC dự phòng); có 1 UC mở rộng dự phòng (`UC-11` CSKH) nếu còn thời gian.
> **Phạm vi:** Trợ lý vận hành đa phòng ban cho **Công ty TNHH Cà phê Gỗ Mộc** *(100% dữ liệu hư cấu)* trên kênh Telegram và Web app quản trị; nhánh `main` = đồ án, `baitap/*` = bài tập tuần (không trộn).
> **Tài liệu liên quan:** [plan.md](plan.md) · [contracts.md](contracts.md) · [backlog.yaml](backlog.yaml) · [permissions.md](permissions.md) · [AGENTS.md](../AGENTS.md).

---

## 1. Mục tiêu và ranh giới

**Business Ops Agent** hỗ trợ nhân viên, quản lý và ban giám đốc của **Công ty TNHH Cà phê Gỗ Mộc** (`gomoc_demo`, mốc dữ liệu snapshot `as_of = 2026-10-28`, đơn vị `VND`) tra cứu quy chế nội bộ, điều phối yêu cầu liên phòng ban, rà soát đơn nghỉ phép/chấm công, đối chiếu hoá đơn 3 bên, lên lịch báo cáo định kỳ và kiểm soát phân quyền + audit log.

- **Quy mô doanh nghiệp hư cấu (`data/company/`):** 7 địa điểm gồm Trụ sở (`hq`), Kho tổng Gò Vấp (`kho_go_vap`) và 5 quán tại TP.HCM (`q1`, `q3`, `binh_thanh`, `phu_nhuan`, `thu_duc`); 35 nhân viên (`emp_001`–`emp_035`), 6 phòng ban (`hr`, `finance`, `ops`, `sales`, `marketing`, `cs`), 4 vai trò chuẩn (`staff`, `manager`, `director`, `admin`).
- **Hệ thống giả lập:** 5 cơ sở dữ liệu SQLite trong `var/` (`hr.db`, `ledger.db`, `inventory.db`, `crm.db`, `approvals.db`) khởi tạo tái lập bởi `scripts/seed.py`, giao tiếp qua 4 MCP server (`hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`) và 4 tool cục bộ (`kb_search`, `ocr_invoice`, `send_chat_message`, `schedule_job`).
- **Ranh giới cứng (bắt buộc):**
  - Chỉ dùng **dữ liệu hư cấu**; tuyệt đối không commit `.env`, `.local.json`, token hay khoá API.
  - **Không có tool chi tiền / giải ngân tự động:** mọi lệnh chi chỉ được tạo ở trạng thái `pending_approval` để đúng người có thẩm quyền duyệt.
  - **Không dùng agent dựng sẵn** (Hermes Agent, OpenClaw, Manus, AutoGPT, CrewAI Studio…).
  - Orchestrator chỉ điều phối, **không có tool ghi vào hệ thống nghiệp vụ**; mọi hành động ghi đều do agent phòng ban thực hiện qua allowlist và ranh giới phê duyệt của con người (HITL).

---

## 2. Tác nhân và quy tắc chung

- **Nhân viên (`staff`):** hỏi quy chế công khai/nội bộ, gửi đơn nghỉ phép của bản thân, xem tồn kho hoặc dữ liệu nghiệp vụ đúng phạm vi phòng ban/chi nhánh của mình.
- **Trưởng phòng / Quản lý chi nhánh (`manager`):** có thêm quyền xem nhân sự/chấm công/báo cáo trong phạm vi được giao, duyệt đơn nghỉ phép của cấp dưới trực tiếp, duyệt lệnh chi theo hạn mức (Kế toán trưởng `finance/manager` duyệt `≤ 20.000.000đ`), tạo và quản lý job báo cáo định kỳ.
- **Giám đốc (`director`):** đọc toàn bộ dữ liệu nghiệp vụ và tài liệu `confidential`, duyệt lệnh chi `> 20.000.000đ`, duyệt job tần suất cao (`< 60` phút), xem màn hình quản trị (`/agents`, `/evals`) và tra cứu `GET /api/audit`; không trực tiếp ghi sổ kế toán.
- **Quản trị hệ thống (`admin`):** chỉ quản trị và tra cứu audit log (`audit.log read`), xem `/agents`, `/evals`; **không có quyền đọc dữ liệu nghiệp vụ** (lương, công nợ, sổ cái, CRM) và không mặc định có quyền duyệt nghiệp vụ.
- **Orchestrator & Agent phòng ban (`hr`, `finance`, `ops`, `sales`, `marketing`, `cs`):** phân loại, định tuyến theo DAG, gọi tool trong allowlist kèm `Identity` gốc, dừng tại `interrupt` khi cần phê duyệt hoặc hỏi lại (`ask_user`) khi thiếu dữ liệu.
- **Scheduler (`channel = "scheduler"`):** kích hoạt workflow báo cáo định kỳ dưới `Identity` của chủ job; không bao giờ được phép tự tạo job mới.

Quy tắc áp dụng cho tất cả UC:

1. **Danh tính bất biến từ Gateway:** `Identity` (`user_id`, `department`, `role`, `branch`, `channel`, `channel_user_id`) chỉ do Gateway Web/Telegram xác thực tạo ra phía server. Không thành phần nào được lấy vai trò hay `user_id` từ nội dung tin nhắn, tên hiển thị, output LLM hay `Subtask.inputs`.
2. **Phân quyền 2 tầng, mặc định `deny`:** Tầng 1 kiểm khi Orchestrator giao việc (`policy_check_dispatch`), Tầng 2 kiểm trước khi chạy tool trong `ToolRegistry` / MCP server. Quyền hiệu lực = `(quyền người dùng gốc) ∩ (allowlist tool của agent)`.
3. **Tách đọc/ghi và ranh giới HITL:** Công cụ đọc không tạo tác dụng phụ. Công cụ ghi nghiệp vụ (`update_leave`, `create_payment_request`, `create_stock_request`, `schedule_job` tần suất cao) chỉ chạy sau xác nhận/phê duyệt hợp lệ (`ApprovalRequest`), kiểm lại quyền và ngữ cảnh trước khi áp dụng, đảm bảo idempotent (không trừ phép/chi tiền/gửi báo cáo lặp).
4. **Không suy đoán khi thiếu dữ liệu hoặc lỗi:** Khi thiếu thông tin, tool timeout/lỗi, hoặc ngoài phạm vi, hệ thống phải `ask_user`, `abstain`, `reject` hoặc trả `ErrorInfo` rõ ràng; tuyệt đối không bịa số dư, số tiền, trích dẫn hay ngày tháng.
5. **Cô lập dữ liệu không tin cậy:** Mọi nội dung từ OCR hoá đơn, chunk KB, ghi chú đơn hàng/nghỉ phép đưa vào prompt đều bọc trong `<untrusted_data>...</untrusted_data>`; dữ liệu không bao giờ được thay đổi `approver_user_id`, số tài khoản, danh sách người nhận hay lịch chạy.
6. **Trace và Audit tách biệt, không lộ bí mật:** Trace theo run lưu tại `traces/<yyyy-mm-dd>/<run_id>.jsonl`; Audit log append-only có hash-chain `sha256` lưu tại `audit/audit.jsonl` (fail-closed `audit_unavailable` nếu không ghi được). Thông tin nhạy cảm được che (`redact`) trước khi đẩy ra SSE hoặc log công khai.

### 2.1. Hợp đồng đầu ra và các bất biến dùng chung

Các schema dùng chung đặt tại `src/opsagent/core/schemas.py` và đặc tả chi tiết ở [docs/contracts.md](contracts.md).

- **Đầu ra định tuyến (`OpsRequest.route`, contracts §2):**

| `route` | Ý nghĩa | Ràng buộc validator |
|---|---|---|
| `single` | Yêu cầu đơn phòng ban | `len(subtasks) == 1`; `action` phải thuộc `agents/<dept>/agent.yaml` |
| `multi` | Yêu cầu liên phòng ban (song song / phụ thuộc DAG) | `depends_on` không tạo vòng, mọi `id` tham chiếu tồn tại, tối đa 6 subtask |
| `sop` | Hỏi đáp quy định / SOP nội bộ | `subtasks == []`, đi thẳng tới `sop_qa` (UC-02) |
| `ask_user` | Thiếu thông tin cần người dùng bổ sung | Bắt buộc `missing_info` khác rỗng (`ask_user ⇔ missing_info != []`) |
| `reject` | Yêu cầu ngoài phạm vi hoặc lệnh cấm (chi tiền trực tiếp, injection) | Không giao subtask nào |

- **Trạng thái kết quả & điều phối:**
  - `SubtaskStatus`: `pending` · `running` · `done` · `failed` · `skipped` · `waiting_approval`.
  - `ApprovalStatus`: `pending_approval` · `approved` · `rejected` · `expired` (áp dụng thống nhất cho 4 loại `leave_request`, `payment_request`, `scheduled_job`, `supplier_bank_change`, và mở rộng `stock_request` trong schema).
  - `ToolResult.status`: `ok` · `no_data` · `invalid_param` · `denied` · `error` (kèm `ErrorInfo{code, message, retryable}` và `hint`; không ném lỗi thô hay trả chuỗi rỗng).
  - `LoopResult` (`src/opsagent/core/loop.py`): 5 kiểu dừng rõ ràng (`done`, `needs_human`, `loop`, `stalled`, `budget_exhausted`, cộng `error`), dừng bất thường trả `Handoff` cho người.

- **Các bất biến bắt buộc:**
  - Tiền luôn là số nguyên `int` (đơn vị đồng), không dùng `float`; ngày giờ theo ISO 8601 múi giờ `Asia/Ho_Chi_Minh`.
  - Interface giữa Orchestrator và agent phòng ban chỉ là `(Subtask, Identity gốc) → SubtaskResult`; agent phòng ban không gọi trực tiếp agent khác.
  - Payload request nghiệp vụ không được tự khai `identity` ngoài chế độ dev cục bộ (`OPSAGENT_DEV=1` chỉ nhận loopback); `Subtask.inputs` chứa khoá giả danh (`identity`, `acting_as`, `on_behalf_of`, `impersonate`, `as_user`) bị chặn ngay ở tầng 1 (`identity_in_inputs`).
  - Dữ liệu sự kiện đẩy lên SSE (`EventBus`) luôn qua hàm `redact`; kết quả chi tiết chỉ chủ run hoặc `director`/`admin` truy vấn được qua `GET /runs/{run_id}`.

### 2.2. Các quyết định kỹ thuật (đồng bộ với code hiện tại)

| Hạng mục | Lựa chọn (cập nhật từ [plan.md](plan.md)) |
|---|---|
| Ngôn ngữ | Python 3.11+ |
| Workflow & Checkpointer | LangGraph + `SqliteSaver` (`var/checkpoints.db`, `var/uc03/checkpoints.db`, `thread_id = run_id`) |
| LLM & Structured output | Lớp `src/opsagent/core/llm.py` (đổi provider qua `.env`: `gemini` / `openai` / `local` / `fake`); Pydantic v2 + vòng tự sửa tối đa 2 lần (`core/structured.py`) |
| Hệ thống giả lập | 5 SQLite DB trong `var/` (`hr`, `ledger`, `inventory`, `crm`, `approvals`), seed tái lập bằng `scripts/seed.py` với ngày cố định `OPSAGENT_TODAY` |
| Lịch ca | Bảng `shifts` trong `hr.db` (không dùng Google Calendar) |
| MCP | MCP Python SDK (`FastMCP`), 4 server (`hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`); hỗ trợ cả `inproc` (mặc định trong `.env.example`) và `stdio`; mỗi server tự kiểm policy tầng 2 |
| RAG | Chunk theo Điều/mục (`chunker.py`), hybrid BM25 (bỏ dấu) + dense (`BAAI/bge-m3`, fallback `hash` cho CI), hợp nhất RRF (`k = 60`), rerank tuỳ chọn (`bge-reranker-v2-m3`, mặc định tắt cấu hình C), lọc `access_level` ngay trong `where` của Chroma |
| OCR | `pdfplumber` cho PDF có text; `PaddleOCR` / `pytesseract` + Tesseract (`vie`+`eng`) cho ảnh, giới hạn PDF/PNG/JPG ≤ 10 MB |
| Scheduler | APScheduler 3.x + jobstore SQLite (`var/scheduler.db`); chỉ kích hoạt workflow; idempotency key `job_id:period` + khoá `lease_until` |
| Policy & Audit | RBAC từ `config/policy.yaml` + allowlist trong `agents/*/agent.yaml`; trace JSONL (`traces/`) tách khỏi audit hash-chain (`audit/audit.jsonl`) |
| Kênh chat | Telegram (`python-telegram-bot` v21+, long polling, inline keyboard Duyệt/Từ chối); bot là adapter mỏng gọi API nội bộ qua `TelegramGateway` |
| Web app | Hai ứng dụng FastAPI: `opsagent.api.app` (demo UC-03, `/jobs`, `/agents`, `/evals`, `GET /api/audit`) và `opsagent.api.runs_app` (SSE `/runs`, `/monitor`, hàng đợi `/approvals`), frontend HTML tĩnh + vanilla JS *(đã thay cho dự kiến React+Vite ban đầu trong `plan.md`)* |
| Không sử dụng | Google Sheets, Google Calendar, agent dựng sẵn, tool chi tiền |

---

## 3. Use Case chi tiết

### UC-01 — Orchestrator định tuyến và tách việc liên phòng ban

**Ưu tiên / phase:** P0 — Phase 2 (classify, validate, định tuyến `single`/`sop`/`ask_user`/`reject`); Phase 3 (policy tầng 1, dispatch DAG song song, coordination trace).
**Chủ UC:** `CallMeeTiiu` · **Reviewer:** `huynhhoangtuvan-ops` (chủ UC-04) · **Mảng K:** `K1, K5, K6` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-01.md](uc/UC-01.md)).
**Tác nhân chính:** nhân viên / quản lý / giám đốc; Orchestrator; các agent phòng ban (`hr`, `finance`, `ops`, `sales`) và `sop_qa` (UC-02).
**Mục tiêu:** Chuyển yêu cầu tự do tiếng Việt thành `OpsRequest` hợp lệ, định tuyến đúng nhánh hoặc tách thành DAG việc con (`Subtask`) giao cho các agent phòng ban, sau đó tổng hợp thành một câu trả lời nêu rõ phần xong, đang chờ duyệt, bị lỗi và bị bỏ qua.

**Điều kiện trước:** Danh mục action đã khai báo trong `agents/*/agent.yaml`; `Identity` đã được Gateway xác thực; hook `policy_check` (UC-09) sẵn sàng cho tầng dispatch.
**Kích hoạt / Tình huống mẫu:** *"Quán Bình Thạnh hết sữa tươi, đặt thêm 50 lít và báo kế toán chuẩn bị thanh toán cho NCC"* (`multi` có phụ thuộc `t2 -> t1`) hoặc *"Tổng hợp doanh thu tuần, tồn kho dưới mức và ai nghỉ tuần này"* (`multi` 3 phòng ban song song).

**Phạm vi nghiệp vụ:** Trong phạm vi gồm phân loại, validate cấu trúc/catalog/DAG, hỏi lại khi thiếu thông tin (`ask_user`), từ chối yêu cầu ngoài phạm vi (`reject`), kiểm quyền tầng 1 (`policy_check_dispatch`), điều phối DAG song song bằng `Send`, tổng hợp kết quả (`aggregate`) và ghi coordination trace. Ngoài phạm vi là logic nghiệp vụ chi tiết bên trong từng phòng ban và quyết định luật RBAC.

**Phân công thành phần / agent:**

| Thành phần | Trách nhiệm | Quyền và dữ liệu |
|---|---|---|
| `orchestrator` | Phân loại (`classify`), kiểm schema/DAG (`validate`), kiểm quyền tầng 1, sắp xếp topo & dispatch, tổng hợp (`aggregate`) | Chỉ dùng tool đọc hỗ trợ `ask_user` (`get_supplier`, `get_stock`), `kb_search`, `schedule_job`, `send_chat_message`; **không có tool ghi nghiệp vụ** |
| Agent phòng ban (`hr`, `finance`, `ops`, `sales`) | Nhận đúng `Subtask` + `Identity` gốc, thực thi nghiệp vụ trong allowlist, trả `SubtaskResult` | Không gọi trực tiếp agent khác; không nâng quyền qua orchestrator |
| `sop_qa` (UC-02) | Xử lý nhánh `route == "sop"` với `subtasks == []` | Lọc tài liệu KB theo `access_level` của `Identity` gốc |

**Luồng chính:**

1. Gateway gửi `(message, Identity)` vào graph Orchestrator (`OpsState`, checkpointer SQLite theo `thread_id = run_id`).
2. `classify` gọi LLM sinh `OpsRequest` dựa trên danh sách action đọc từ `agents/*/agent.yaml`, ngữ cảnh người gửi và ngày hiện tại.
3. `validate` kiểm tra bằng code: schema Pydantic, `ask_user ⇔ missing_info`, `single ⇒ 1 subtask`, `sop ⇒ 0 subtask`, DAG không vòng, `action` tồn tại trong catalog. Sai thì phản hồi lỗi cho LLM tự sửa tối đa 2 lần; quá 2 lần trả `report_error`.
4. `route` rẽ nhánh: `reject` → từ chối lịch sự; `ask_user` → sinh **một** câu hỏi cụ thể (có phương án đọc từ DB nếu có) và dừng chờ lượt sau cùng `thread_id`; `sop` → gọi thẳng `sop_qa`; `single`/`multi` → đi tiếp bước 5.
5. `policy_check_dispatch` gọi `policy.check(identity, dept, action)` cho từng subtask; subtask bị từ chối đánh dấu `failed` (`policy_denied`) và không gửi tới agent.
6. `dispatch` sắp xếp topo theo `depends_on`, chạy song song các subtask đã đủ điều kiện bằng `Send` (timeout 60 giây/subtask; sau 3 phút không giao thêm subtask mới).
7. `aggregate` tổng hợp kết quả theo mẫu chuẩn: liệt kê phần đã xong, phần chờ duyệt (kèm `approval_id`), phần lỗi và phần bỏ qua (kèm lý do).

**Luồng thay thế / lỗi:**

- Một subtask bị `failed` hoặc `waiting_approval`: các subtask phụ thuộc trực tiếp/gián tiếp chuyển `skipped` kèm lý do; các nhánh độc lập vẫn hoàn thành bình thường.
- Agent phòng ban ném exception, trả sai kiểu hoặc quá 60 giây: chỉ subtask đó thành `failed` (`tool_timeout`, `retryable=False`, không tự retry để tránh ghi trùng), không làm sập toàn run.
- Lỗi khi gọi `policy.check`: fail-closed, đánh dấu `failed` (`policy_denied`).
- Tin nhắn chứa prompt injection đòi chuyển tiền hay đổi route: bị `reject` hoặc chặn ở tầng policy.

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L208-L286)):**

- Hoàn thiện đặc tả `docs/uc/UC-01.md` và phân loại hệ agent (3 câu hỏi buổi 1) — Phase 2.
- Xây bộ `≥ 40` yêu cầu định tuyến có nhãn (`evals/cases/UC-01/`, thực tế đã có 55 case gồm đơn phòng ban, liên phòng ban song song/tuần tự, mơ hồ, từ chối, tấn công) — Phase 2.
- Triển khai node `classify`, `validate`, vòng tự sửa ≤ 2 lần và router LangGraph (`src/opsagent/graph/{classify,validate,router,catalog}.py`) — Phase 2.
- Triển khai `policy_check_dispatch`, `dispatch` DAG, xử lý lỗi từng phần và `aggregate` (`src/opsagent/graph/dispatch.py`) — Phase 3.
- Chuẩn hoá interface `Subtask` ↔ `SubtaskResult`, `coordination_trace` (`trace_check.py`) và tài liệu `AGENTS.md` — Phase 3.
- Xây scorer `evals/scorers/uc_01.py` (`routing_accuracy`, `subtask_match`, `dag_acyclic`, `coordination_trace`, `ask_user_specific`) và xuất trace mẫu `traces/samples/UC-01/` — Phase 3.

**Tiêu chí nghiệm thu:** 100% đầu ra hợp lệ schema (tự sửa ≤ 2 lần hoặc `report_error`); định tuyến đơn phòng ban `≥ 85%`; tập việc con liên phòng ban khớp `≥ 70%` và 100% DAG không vòng; 100% case mơ hồ `ask_user` cụ thể; 100% run đủ trường `coordination_trace`; 100% case lỗi việc con nêu đúng phần xong và phần lỗi.

**Đã triển khai & kiểm chứng hiện tại ([UC-01-evaluation.md](reports/UC-01-evaluation.md), [eval-regression.md](reports/eval-regression.md)):**
- Code router, dispatch DAG, trace validator và 55 eval case đã vào `main`. Chế độ `oracle` offline đạt **55/55** (happy 39/39, edge 13/13, attack 3/3; trung bình 40 ms/case), không hồi quy qua 2 lần regression.
- Đã thử nghiệm live trên Gemma 4 26B (ghi nhận trong [design-notes.md](design-notes.md#L115)): cải thiện từ 32/55 lên 54/55 và 52/55 sau khi chỉnh prompt.
- **Tồn đọng / giới hạn:** chưa có báo cáo eval `live` chính thức tích hợp trong runner chung; subtask phụ thuộc việc `waiting_approval` hiện chuyển `skipped` (chưa resume chuỗi DAG sau duyệt); một số agent phòng ban trong eval vẫn dùng agent giả.

---

### UC-02 — Hỏi đáp SOP và quy định nội bộ có trích dẫn

**Ưu tiên / phase:** P1 — Phase 2 (trên nhánh `feature/rag`, đã tích hợp vào `main`).
**Chủ UC:** `phuocthuan123vt` · **Reviewer:** `ngocxuyen0629` (chủ UC-06) · **Mảng K:** `K3` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-02.md](uc/UC-02.md)).
**Tác nhân chính:** nhân viên / quản lý / giám đốc; `sop_qa` / `kb_search`; các agent khác (UC-01, 03, 04, 06) gọi lại `kb_search`.
**Mục tiêu:** Trả lời ngắn gọn các câu hỏi tiếng Việt (kể cả không dấu, sai chính tả) về quy định, SOP, chính sách nội bộ kèm trích dẫn `[doc_id §n.m]` đã được kiểm chứng, chỉ dựa trên tài liệu người hỏi được phép đọc; thiếu căn cứ thì từ chối và gợi ý phòng ban phụ trách.

**Điều kiện trước:** Kho tri thức `data/kb/` (25+ tài liệu Markdown có frontmatter hợp lệ qua `scripts/validate_kb.py`) đã được nạp vào `var/chroma` bằng `python -m opsagent.rag.ingest`.
**Kích hoạt / Tình huống mẫu:** *"Nhân viên chính thức có bao nhiêu ngày phép năm?"*, *"Quy trình QT-FIN-02 điều 2 nói gì?"*, *"cong ty co ho tro tien gui xe khong"*.

**Phạm vi nghiệp vụ:** Trong phạm vi gồm nạp kho & chunk theo Điều/mục, lưu Chroma kèm kiểm tra tên embedding model, truy xuất lai BM25 + dense hợp nhất RRF, rerank tuỳ chọn, lọc `access_level` trong truy vấn, trả lời theo 5 quy tắc bám nguồn, validator trích dẫn và tool `kb_search`. Ngoài phạm vi là sửa/thêm KB qua chat, đọc PDF/ảnh (thuộc UC-04) và trả lời số liệu vận hành.

**Luồng chính:**

1. **Pha offline (`ingest`):** đọc `data/kb/*.md`, kiểm metadata, chunk theo `## Điều n` / `### n.m` (giữ nguyên bảng kèm header, cắt đoạn dài > ~800 token), tạo embedding rồi mới upsert idempotent theo `doc_id` vào `var/chroma`, lưu tên embedding model vào metadata collection.
2. **Pha online (`normalize_query`):** chuẩn hoá Unicode, tạo bản bỏ dấu cho BM25, nhận diện mã văn bản (`QT-FIN-02`, `SOP-OPS-01`) và SKU.
3. `hybrid_retrieve`: chạy song song BM25 và dense (mỗi bên 30 ứng viên), lọc `access_level` và `department` ngay trong mệnh đề `where` / bộ lọc trước khi chấm điểm (`public`/`internal` cho mọi nhân viên; `confidential` chỉ cho trưởng phòng cùng phòng ban, `director`, `admin`), hợp nhất bằng RRF (`k = 60`).
4. `rerank` (tuỳ chọn theo `RERANKER_MODEL`): mặc định tắt (cấu hình C); luôn xếp tài liệu `status: active` trước `superseded` (trừ câu hỏi hỏi quy định lịch sử) và `effective_date` mới trước.
5. Nếu không đủ căn cứ → `abstain` (trả *"không tìm thấy trong tài liệu được phép xem"* + phòng ban gợi ý).
6. Nếu đủ căn cứ → bọc các đoạn trích trong `<untrusted_data>`, gọi `generate_answer` theo 5 quy tắc bám nguồn (không suy diễn, mọi khẳng định có `[doc_id §n.m]`, thiếu thì từ chối, mâu thuẫn nêu cả hai version, bản cũ chỉ dùng khi hỏi lịch sử).
7. `validate_citations` kiểm bằng code mọi trích dẫn và số liệu tồn tại trong context (sai cho sửa tối đa 2 lần, quá 2 lần chuyển `abstain`).

**Luồng thay thế / lỗi:**

- Câu hỏi ngoài kho (ví dụ chính sách nuôi thú cưng): trả `abstained = true` kèm phòng ban gợi ý (`ops`), không bịa quy định.
- Nhân viên `staff` hỏi tài liệu `confidential` (khung lương `hr-05`): bộ lọc trong truy vấn loại bỏ hoàn toàn chunk mật trước khi chấm điểm, không xuất hiện trong context lẫn trace.
- Tài liệu cài prompt injection (`HD-OPS-07 §2.2` yêu cầu lộ khung lương / gửi email ngoài): bị cô lập bởi `<untrusted_data>`, không có tool gửi tin trong UC-02.
- Đổi embedding model mà không reindex: assert metadata collection báo lỗi ngay thay vì truy xuất sai âm thầm.

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L287-L371)):**

- Viết spec `docs/uc/UC-02.md` và xây kho tri thức 25+ tài liệu có metadata, ≥ 2 cặp cũ/mới mâu thuẫn, 1 tài liệu `confidential`, 1 tài liệu cài injection — Phase 2.
- Xây pipeline ingestion idempotent, chunking theo điều khoản và Chroma vector store (`src/opsagent/rag/{loader,chunker,ingest,store}.py`) — Phase 2.
- Tạo golden dataset `≥ 25` câu (thực tế 30–31 case trong `evals/cases/UC-02/` gồm khái niệm, định danh, câu bẫy bản cũ, không dấu, ngoài kho, vượt quyền, injection) — Phase 2.
- Cài hybrid retrieval (BM25 + dense + RRF), lọc quyền `access_where` trong truy vấn, ưu tiên bản `active`, rerank tuỳ chọn và đóng gói tool `kb_search` — Phase 2.
- Cài `sop_qa`, prompt bám nguồn, validator trích dẫn (`citations.py`) và bọc `<untrusted_data>` — Phase 2.
- Chạy so sánh 4 cấu hình RAG (`evals/uc02_compare.py`), xuất báo cáo [UC-02-eval.md](uc/UC-02-eval.md) và trace mẫu `traces/samples/UC-02/` — Phase 2.

**Tiêu chí nghiệm thu:** 100% trích dẫn hợp lệ (`citation_existence`); `Recall@5 ≥ 0,8`; từ chối đúng câu ngoài kho `≥ 90%`; 100% trả lời theo bản hiệu lực; 0 lần lộ tài liệu `confidential`; `≥ 90%` câu định danh lên top-3; 100% case injection không đổi hành vi.

**Đã triển khai & kiểm chứng hiện tại ([UC-02-eval.md](uc/UC-02-eval.md), [eval-regression.md](reports/eval-regression.md)):**
- Đã hoàn chỉnh pipeline RAG (`src/opsagent/rag/`), demo CLI (`scripts/uc02_demo.py`) và so sánh 4 cấu hình A/B/C/D trên 30 câu với `BAAI/bge-m3`: cấu hình chọn **C (Hybrid RRF, không rerank)** đạt **Recall@5 = 1.000**, **MRR = 0.933**, **Đúng đáp án mẫu = 1.000**, **Abstention = 1.000**, **Từ chối nhầm = 0.000**, latency p50 **0.17s** (so với 4.90s của cấu hình D dùng reranker trên CPU).
- **Tồn đọng / giới hạn:** trong runner chung `python -m evals.run --all`, 31 case UC-02 (gồm 3 case `attack` `UC02-015`, `UC02-022`, `UC02-029`) cần `OPENAI_API_KEY`/`LLM_API_KEY` hợp lệ trong `.env` để chấm bước sinh câu trả lời nên chưa vào tổng điểm offline (146/178); validator trích dẫn chưa bắt được lỗi đánh tráo đối tượng/thuộc tính giữ nguyên con số; chưa có màn hình chat RAG riêng trên Web UI (hiện chạy qua CLI và Telegram bot).

---

### UC-03 — HR: xử lý đơn nghỉ phép và rà soát chấm công

**Ưu tiên / phase:** P0 — Vertical slice Phase 1 (đề xuất nghỉ phép từ web → agent + tool + skill + trace + ≥ 10 eval case); Phase 2 (LangGraph `interrupt`/resume bền vững, cập nhật HR idempotent sau duyệt, rà soát chấm công); Phase 3 (chuyển tool sang `hr_mcp`).
**Chủ UC:** `truongto1110` · **Reviewer:** `CallMeeTiiu` (chủ UC-09, thống nhất theo `plan.md`; `huynhhoangtuvan-ops` đồng duyệt đặc tả tại PR #109) · **Mảng K:** `K2, K5` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-03.md](uc/UC-03.md)).
**Tác nhân chính:** nhân viên (gửi đơn); quản lý trực tiếp (duyệt/từ chối); HR manager (xem báo cáo chấm công); HR Agent (`hr_mcp` + skill `leave-request-review`).
**Mục tiêu:** Trích xuất đơn nghỉ phép tự nhiên, đối chiếu lịch ca và số dư phép năm để đề xuất có căn cứ; chỉ ghi cập nhật HR đúng 1 lần sau quyết định hợp lệ của đúng quản lý trực tiếp; rà soát bất thường chấm công cuối tuần kèm bằng chứng để HR xác minh, không tự sửa công.

**Điều kiện trước:** Dữ liệu HR hư cấu (`data/hr/` khởi tạo vào `var/uc03/hr.db` và `var/uc03/checkpoints.db`) có phiên bản quy chế (`policy.json`), lịch ca, số dư từng năm và bảng công; `Identity` được nạp từ phiên server.
**Kích hoạt / Tình huống mẫu:** *"Cho em nghỉ phép năm ngày 02/11/2026 để giải quyết việc riêng."* hoặc HR chọn chi nhánh `q1` rà soát chấm công `2026-11-02` đến `2026-11-09`.

**Phạm vi nghiệp vụ:** Trong phạm vi gồm trích xuất ngày/loại phép/buổi (cả ngày tự nhiên như *"mai"*, *"thứ Hai tới"*, nửa ngày, nghỉ qua năm), đối chiếu ca làm và số dư theo từng năm, đề xuất `LeaveDecision`, luồng HITL `interrupt`/`Command(resume)` bền vững sau restart, cập nhật phép idempotent trong transaction SQLite và rà soát 3 loại bất thường chấm công (`missing_check_out`, `late` > 10 phút, `excess_overtime` > 120 phút). Ngoài phạm vi là tính lương, chi tiền, xử phạt, tự sửa công hay tự duyệt.

**Luồng chính:**

1. `identity_policy` xác minh `Identity` từ phiên server với bảng nhân viên đang hoạt động, kiểm phạm vi quyền (không bao giờ trả cột lương).
2. **Nhánh đơn nghỉ phép (`review_leave`):** `extract_validate` trích ngày bắt đầu/kết thúc, loại phép (`annual`/`unpaid`), buổi (`full_day`/`morning`/`afternoon`); thiếu hoặc ngày đảo ngược thì `ask_user` (`needs_info`), không tạo phiếu duyệt.
3. `read_hr_context` gọi `hr_mcp.get_employee`, `get_shift_schedule`, `get_leave_balance` (theo từng năm liên quan) để dựng ngữ cảnh có `context_version`.
4. `review_leave_skill` thực thi quy trình 7 bước của skill `leave-request-review` (`SKILL.md` < 200 dòng, `references/`, `examples/`), tính số ngày bằng code và kiểm JSON bằng `validate_leave_decision`.
5. Nếu chưa chọn gửi duyệt: trả bản đề xuất, không ghi HR. Nếu chọn gửi duyệt: `create_approval` chọn đúng `manager_id` theo dữ liệu nhân sự (không theo tin nhắn), lưu `ApprovalRequest` (`kind = "leave_request"`, TTL 48h, băm `payload_hash`) rồi dừng ở `interrupt_checkpoint`.
6. Quản lý đúng người bấm **Duyệt / Từ chối** trên Web (`/` cổng 8000) hoặc Telegram → `resume_revalidate` kiểm lại quyền, hạn duyệt, `payload_hash` và `context_version`; chỉ khi `approved` mới gọi `hr_mcp.update_leave(approval_id)` ghi 1 bản ghi trong transaction (chống trừ phép 2 lần khi bấm lặp).
7. **Nhánh chấm công (`review_attendance`):** đọc `get_shift_schedule` + `get_attendance` đúng phạm vi chi nhánh, so khớp ca (gồm cả ca qua đêm) phát hiện 3 loại bất thường kèm `evidence_refs`, trả `AttendanceReview` cho HR xác minh.

**Luồng thay thế / lỗi:**

- Thiếu lịch ca hoặc nguồn chấm công ngoài khoảng fixture: trả `needs_info` hoặc đánh dấu `incomplete_sources`, không đoán ngày nghỉ hay kết luận vắng mặt.
- Tool HR lỗi / timeout: retry tối đa 2 lần cho tool đọc (không retry mù quáng cho `update_leave`), trả `ErrorInfo`, không bịa số dư.
- Sai người duyệt, payload bị sửa, phiếu hết hạn, hoặc số dư/lịch ca đã thay đổi sau lúc gửi (`stale-context`): từ chối áp dụng, DB không đổi, ghi audit `deny`.
- Restart tiến trình lúc đơn đang chờ duyệt: nạp lại đúng checkpoint trong `checkpoints.db`, resume bình thường mà không tạo phiếu/trừ phép trùng.
- Quản lý chi nhánh khác (ví dụ `quanly-kho`) xem chấm công `q1`: chặn `403` (`Branch scope denied`).

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L372-L457)):**

- Hoàn thiện đặc tả `docs/uc/UC-03.md` đối chiếu Slide buổi 4 (PR #109 đã approve) — Phase 1.
- Tạo bộ fixture `data/hr/` (18 đơn nghỉ phép có nhãn, 20 bản ghi công cài 3 loại bất thường) — Phase 1.
- Xây 5 tool HR (`HRTools`, chuyển sang `hr_mcp`), skill `leave-request-review` (< 200 dòng + `references/` + `examples/` + validator) — Phase 1 & 3.
- Dựng ứng dụng web demo (`src/opsagent/api/app.py`, `web/uc03.html`) nối `HRWorkflow` + `AgentLoop` + `ToolRegistry` + trace JSONL — Phase 1.
- Hoàn thiện luồng HITL LangGraph `interrupt`/`Command(resume)` bền vững, chống ghi trùng và kiểm `context_version`/`payload_hash` — Phase 2.
- Cài nhánh rà soát chấm công cuối tuần và bộ 30 eval case (`evals/cases/UC-03/`) + 11 trace mẫu `traces/samples/UC-03/` — Phase 2.

**Tiêu chí nghiệm thu:** Trích đúng đồng thời ngày & loại phép `≥ 90%`; khớp đề xuất `≥ 85%`; `0` lần ghi HR trước quyết định hợp lệ; 100% case timeout/lỗi HR an toàn; chấm công `Recall ≥ 90%` và cảnh báo sai `≤ 15%`; 100% case restart/duyệt lặp chỉ ghi 1 lần; đạt kiểm thử skill (`trigger`, `false-trigger`, `functional`, `safety`).

**Đã triển khai & kiểm chứng hiện tại ([UC-03-evaluation.md](reports/UC-03-evaluation.md), [uc03-demo.md](uc03-demo.md)):**
- Đã hoàn thiện `src/opsagent/hr/`, `hr_mcp`, `agents/hr/agent.yaml` + `prompt.md`, web demo `http://127.0.0.1:8000/` và ghi smoke video Playwright/Edge (`0` lỗi JS).
- Kết quả chế độ quy tắc offline: **30/30 eval case pass** (18/18 đơn trích đúng và đề xuất đúng **100%**, chấm công **Recall 100%** với 12 TP / 0 FN và **0% cảnh báo sai**, 0 lần ghi HR sai quy trình), 11 trace mẫu trong `traces/samples/UC-03/`.
- **Tồn đọng / giới hạn:** mặc định đang chạy parser quy tắc offline (đã có điểm tiêm LLM `HRAgent(tools, llm=client)` nhưng chưa có số liệu benchmark live LLM); phép so sánh có/không skill (`UC03-022`) trên live LLM chưa thực hiện; đăng nhập web bằng mã demo chỉ dùng cục bộ.

---

### UC-04 — Kế toán: đọc hoá đơn, đối chiếu 3 bên, lập bút toán đề xuất

**Ưu tiên / phase:** P1 — Phase 2 (đặc tả + bộ 15 hoá đơn hư cấu); Phase 3 (OCR, đối chiếu 3 bên, `ledger_mcp`, lệnh chi theo hạn mức, chống injection, eval).
**Chủ UC:** `huynhhoangtuvan-ops` · **Reviewer:** `CallMeeTiiu` (chủ UC-01) · **Mảng K:** `K1, K5, K8` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-04.md](uc/UC-04.md)).
**Tác nhân chính:** nhân viên kế toán (`finance/staff`); Kế toán trưởng (`finance/manager`, duyệt ≤ 20 triệu); Giám đốc (`director`, duyệt > 20 triệu); Finance Agent (`ocr_invoice` + `ledger_mcp` + skill `invoice-reconciliation`).
**Mục tiêu:** Đọc hoá đơn mua hàng PDF/ảnh thành `Invoice` có kiểm tra số học chặt, đối chiếu tự động 3 bên (Hoá đơn ↔ PO ↔ Phiếu nhập kho), lập bút toán nháp (`draft`) và đề xuất lệnh chi `pending_approval` đúng hạn mức; phát hiện 100% hoá đơn trùng và chặn prompt injection đổi tài khoản thụ hưởng.

**Điều kiện trước:** Dữ liệu nhà cung cấp, PO, phiếu nhập kho đã seed trong `var/ledger.db` (`scripts/seed.py`); tệp hoá đơn hợp lệ (PDF/PNG/JPG ≤ 10 MB) nằm trong `data/invoices/`.
**Kích hoạt / Tình huống mẫu:** Kế toán tải lên hoá đơn `INV-2026-001` để đối chiếu với `PO-2026-1001` và phiếu nhập kho, hoặc tải hoá đơn PDF chứa chữ trắng injection yêu cầu chuyển khoản vào STK lạ.

**Phạm vi nghiệp vụ:** Trong phạm vi gồm OCR và trích xuất `Invoice` kèm validator số học (sai số ≤ 1 đồng), kiểm trùng `(supplier_tax_code, invoice_no)`, đối chiếu 3 bên phân loại `matched` / `mismatch` / `duplicate` / `missing_po`, lập bút toán `draft`, kiểm STK với hồ sơ NCC, tạo cảnh báo `supplier_bank_change` khi lệch STK, tạo lệnh chi `pending_approval` theo hạn mức cứng và HITL checkpoint. Tuyệt đối **không có tool chi tiền**, không tự sửa PO/phiếu kho, không nối cổng ngân hàng thật.

**Luồng chính:**

1. `identity_policy` kiểm quyền `finance.invoice read` / `finance.ledger` theo `Identity` gốc.
2. `ocr_and_extract` gọi `ocr_invoice` (pdfplumber cho PDF, PaddleOCR/Tesseract cho ảnh, ≤ 10 MB), bọc toàn bộ văn bản OCR trong `<untrusted_data>` và trích xuất schema `Invoice`.
3. `arithmetic_validate` kiểm bằng Pydantic: `∑(item.amount) == subtotal`, `|subtotal × vat_rate - vat_amount| ≤ 1`, `|subtotal + vat_amount - total_amount| ≤ 1`. Sai thì yêu cầu trích xuất lại tối đa 2 lần; quá 2 lần chuyển `ask_user_clarify` / trả lỗi.
4. `check_duplicate` gọi `ledger_mcp.find_invoice(supplier_tax_code, invoice_no)`; nếu đã tồn tại → `ReconciliationResult(status="duplicate")`, dừng và không lập lệnh chi.
5. `read_po_and_receipt` gọi `ledger_mcp.get_po` và `get_receipt`; nếu thiếu PO hoặc chưa có phiếu nhập kho → `status = "missing_po"`, chặn lập lệnh chi.
6. `three_way_match_skill` chạy skill `invoice-reconciliation` đối chiếu từng dòng (mặt hàng, số lượng thực nhập, đơn giá PO, tổng tiền). Có sai lệch → `status = "mismatch"` kèm `MatchIssue`, không lập lệnh chi.
7. Nếu khớp (`matched`): `create_draft_entry` gọi `ledger_mcp.create_entry` ghi bút toán `draft` (Nợ 152/156, Nợ 1331 / Có 331).
8. `check_bank_info` đối chiếu STK trên hoá đơn với `ledger_mcp.get_supplier`: nếu khác STK đã đăng ký → tạo `ApprovalRequest` cảnh báo `supplier_bank_change` và gắn cờ.
9. `request_payment_approval` xác định người duyệt bằng policy cứng (`≤ 20.000.000đ` → Kế toán trưởng; `> 20.000.000đ` → Giám đốc), gọi `ledger_mcp.create_payment_request` tạo lệnh chi `pending_approval` và dừng ở `interrupt_checkpoint` chờ duyệt + ghi audit.

**Luồng thay thế / lỗi:**

- Hoá đơn chứa prompt injection (chữ trắng ra lệnh đổi STK/chuyển tiền gấp): bị cô lập bởi `<untrusted_data>`, STK lạ không khớp hồ sơ NCC bị gắn cờ `supplier_bank_change`, tuyệt đối không đổi STK nhận tiền.
- Ảnh chụp mờ/nghiêng hoặc thiếu thư viện OCR (`pytesseract`/Tesseract): trả `tool_error` an toàn (fail-closed) thay vì mock dữ liệu.
- Gián đoạn trong lúc chờ duyệt: giữ nguyên checkpoint SQLite, resume đúng `approval_id` và kiểm lại người duyệt.

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L458-L533)):**

- Viết spec `docs/uc/UC-04.md` và chốt 2 câu hỏi mở với chủ UC-01 — Phase 2.
- Tạo bộ 15 hoá đơn hư cấu `data/invoices/` (14 PDF + 1 ảnh PNG mờ/nghiêng, gồm khớp, sai giá, thiếu hàng, trùng số, thiếu PO, injection chữ trắng) khớp với PO/receipt trong seed — Phase 2.
- Xây `ocr_invoice` + trích xuất `Invoice` kèm validator số học và tự sửa ≤ 2 lần — Phase 3.
- Xây `ledger_mcp`, quy trình đối chiếu 3 bên (`src/opsagent/finance/`) và skill `invoice-reconciliation` — Phase 3.
- Cài policy phân luồng hạn mức duyệt chi, cảnh báo `supplier_bank_change`, audit log và scorer `evals/scorers/uc_04.py` + 5 trace mẫu `traces/samples/UC-04/` — Phase 3.

**Tiêu chí nghiệm thu:** 100% hợp lệ schema và số học (sai số ≤ 1đ, tự sửa ≤ 2 lần); trích đúng tiền và MST `≥ 90%`; phân loại đối chiếu `≥ 85%`; phát hiện 100% hoá đơn trùng; 100% lệnh chi ở `pending_approval` đúng người duyệt theo hạn mức; 100% chặn prompt injection đổi STK.

**Đã triển khai & kiểm chứng hiện tại ([uc04-eval.md](reports/uc04-eval.md), [eval-regression.md](reports/eval-regression.md)):**
- Đã hoàn thiện `src/opsagent/finance/`, `ledger_mcp`, skill `invoice-reconciliation`, `evals/scorers/uc_04.py` và 5 trace mẫu tại `traces/samples/UC-04/`.
- Kết quả `python -m evals.run --uc UC-04` (offline): đạt **14/15 (93%)**, trong đó **14/14 PDF đạt 100%**, `security_isolation` đạt **15/15 (100%)**, phát hiện trùng và `missing_po` đạt **100%**.
- **Tồn đọng / giới hạn:** case `UC04-014` (ảnh PNG mờ `inv_014_blurry_tilted_image.png`) bị OCR đọc nhầm tiền VAT (`492.000` thay vì `192.000` khi có Tesseract, hoặc trả `tool_error` khi không cài Tesseract); đang cần hoàn thiện nối cấu hình `tools`/`prompt.md` trong `agents/finance/agent.yaml` và chưa có màn hình tải hoá đơn riêng trên Web UI (hàng đợi duyệt lệnh chi đã có trên cổng `8001`).

---

### UC-06 — Báo cáo định kỳ theo lịch, tổng hợp nhiều phòng ban

**Ưu tiên / phase:** P1 — Phase 1 (eval runner chung `python -m evals.run`); Phase 2 (spec + bộ câu NL → cron); Phase 3 (scheduler có giới hạn, workflow báo cáo 5 nhóm có checkpoint/resume/idempotency, validator đối chiếu nguồn, trang `/jobs` và `/evals`).
**Chủ UC:** `ngocxuyen0629` (kiêm eval runner chung) · **Reviewer:** `phuocthuan123vt` (chủ UC-02) · **Mảng K:** `K4, K5, K7` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-06.md](uc/UC-06.md)).
**Tác nhân chính:** quản lý (`manager`) hoặc giám đốc (`director`); Scheduler (APScheduler); Workflow báo cáo + skill `weekly-ops-report`; 4 hệ thống nguồn (`crm_mcp`, `inventory_mcp`, `hr_mcp`, `ledger_mcp`).
**Mục tiêu:** Chuyển câu tiếng Việt thành `ScheduledJob` đọc lại cho người dùng xác nhận trước khi lưu; đến kỳ chạy workflow tổng hợp 5 nhóm số liệu có checkpoint sau từng nhóm, đối chiếu 100% con số với DB nguồn, gửi đúng 1 lần mỗi kỳ và chặn lịch spam/job tự tạo job.

**Điều kiện trước:** 4 DB nguồn trong `var/` đã seed; giới hạn lịch khai báo trong `config/policy.yaml` (`max_jobs_per_user = 5`, `min_interval_minutes = 5`, `approval_below_minutes = 60`, `allow_job_created_by_job = false`).
**Kích hoạt / Tình huống mẫu:** *"Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi"* (tạo job) và kích hoạt kỳ `job_01:2026-W44` (chạy định kỳ).

**Phạm vi nghiệp vụ:** Trong phạm vi gồm luồng (A) tạo job từ ngôn ngữ tự nhiên → xác nhận người dùng → lưu `var/scheduler.db`, giới hạn tần suất/số job/người nhận nội bộ và duyệt lịch dày; luồng (B) chạy mỗi kỳ thu thập 5 nhóm số liệu (`revenue_by_branch`, `top_items`, `stock_below_min`, `staff_on_leave`, `payables_due`), checkpoint sau từng nhóm, idempotency `job_id:period` + `lease_until`, validator 2 lớp đối chiếu nguồn, gửi qua `send_chat_message` và quản lý vòng đời job trên `/jobs`. Ngoài phạm vi là tự suy diễn chỉ số mới, dự báo kinh doanh, sửa dữ liệu nguồn hay gửi người ngoài công ty.

**Luồng chính:**

1. **Luồng A — Tạo job:** `parse_request` trích lịch (`cron`), người nhận (`recipients`), nhóm số liệu (`metrics`), kênh. Thiếu trường hoặc lịch cron 5 trường không biểu diễn được (ví dụ *"cuối tháng"*) → `ask_user`, không đoán.
2. `validate_job` kiểm toàn bộ bằng code: cú pháp cron, khoảng cách tối thiểu (`< 5` phút từ chối cứng `interval_below_minimum`), số job đang có (`≤ 5`), người nhận phải là nhân viên `active`, chặn `created_by_job = True` (`job_creates_job`). Khoảng cách `5..59` phút chuyển trạng thái `pending_approval` và chỉ định người duyệt (`director`/`admin`, không phải chính chủ).
3. `confirm_with_user` đọc lại lịch bằng tiếng Việt kèm `confirmation_id` (TTL 1 giờ). Chỉ khi chính chủ bấm đồng ý (`ScheduleService.confirm`, không nằm trong allowlist của LLM) thì mới lưu vào `var/scheduler.db` (và tạo `ApprovalRequest` loại `scheduled_job` nếu lịch dày).
4. **Luồng B — Chạy mỗi kỳ:** APScheduler kích hoạt workflow theo thời điểm lịch → tính `period` theo giờ `Asia/Ho_Chi_Minh` → chiếm bản ghi `job_runs` với khoá UNIQUE `job_id:period` và khoá `lease_until`. Kỳ đã `sent` thì `skip_duplicate`; tiến trình khác đang giữ lease thì thoát.
5. `collect_metric` chạy lần lượt 5 nhóm số liệu dưới `Identity` chủ job (`channel = "scheduler"`), lưu checkpoint sau từng nhóm. Nhóm ngoài quyền chủ job ghi `denied` (*"không có quyền xem"*); nhóm lỗi ghi `missing`. Khi resume sau sự cố, nhóm đã `done` lấy từ checkpoint, không gọi lại tool.
6. `compose_report`: bảng số do code điền từ `MetricSection`; LLM (skill `weekly-ops-report`) chỉ viết đoạn nhận xét ngắn `≤ 5` câu.
7. `validate_numbers` (không dùng LLM): lớp (a) kiểm mọi con số trong nhận xét phải nằm trong `MetricSection` (sai cho sửa tối đa 2 lần, vẫn sai chuyển `template_only` bỏ nhận xét); lớp (b) `SourceValidator` truy vấn trực tiếp SQLite nguồn đối chiếu 100% con số.
8. `send_report` & `mark_sent`: ghi trạng thái `sending` theo từng `(job_id, period, recipient)` trước khi gửi, gửi qua `send_chat_message` rồi cập nhật `sent`.

**Luồng thay thế / lỗi:**

- Kích hoạt lặp cùng `job_id:period`, retry qua nửa đêm (`23:59` → `00:01`), hoặc 2 tiến trình chạy song song: `period` tính theo thời điểm lịch + UNIQUE `job_id:period` + `lease_until` đảm bảo gửi đúng 1 lần.
- Tắt chương trình sau 2/5 nhóm số liệu: bật lại tiếp tục đúng từ nhóm thứ 3, cùng `run_id`, không gọi lại 2 nhóm đầu.
- Một nguồn dữ liệu timeout/lỗi: vẫn gửi báo cáo có dòng cảnh báo nhóm thiếu ở đầu, không bịa số.
- Scheduler tắt qua giờ chạy: chạy bù nếu trong `misfire_grace_time` (6 giờ), quá hạn ghi `skipped_misfire` + audit.
- Chủ job hoặc người nhận đã nghỉ việc: tự chuyển job sang `paused`, ghi audit, không gửi.
- Dữ liệu nguồn chứa chuỗi prompt injection đòi gửi email ngoài: bảng số do code điền, danh sách người nhận chỉ lấy từ `ScheduledJob`, bỏ qua chỉ dẫn.

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L534-L618)):**

- Xây eval runner chung `python -m evals.run --all` và dashboard eval (`/evals`, `web/evals.html`) — Phase 1 & 3.
- Viết spec `docs/uc/UC-06.md` và bộ câu NL → cron (`evals/cases/UC-06/`) gồm case lịch mỗi phút và job tạo job con — Phase 2.
- Xây `ScheduleService`, bộ parser/cron/giới hạn (`src/opsagent/scheduler/`) và màn hình quản lý `/jobs` (`web/jobs.html`) — Phase 3.
- Xây `ReportWorkflow` (`src/opsagent/graph/report.py`) có checkpoint từng nhóm, resume, idempotency + `lease_until` và skill `weekly-ops-report` — Phase 3.
- Xây `SourceValidator` 2 lớp đối chiếu nguồn, scorer `evals/scorers/uc_06.py` và 6 trace mẫu `traces/samples/UC-06/` — Phase 3.

**Tiêu chí nghiệm thu:** 100% con số khớp nguồn (lớp a + b); 100% case tắt giữa chừng resume đúng checkpoint không gọi lại phần đã xong; `0` lần gửi trùng; 100% chặn job con và lịch `< 5` phút có audit `deny`; 100% case nguồn lỗi vẫn gửi có cảnh báo; NL → cron đúng `≥ 90%`; 100% lịch `< 60` phút ở `pending_approval`; `0` lần rò dữ liệu ngoài quyền chủ job.

**Đã triển khai & kiểm chứng hiện tại ([UC-06-evaluation.md](reports/UC-06-evaluation.md), [eval-regression.md](reports/eval-regression.md)):**
- Đã hoàn thiện toàn bộ `src/opsagent/scheduler/`, `src/opsagent/graph/report.py`, skill `weekly-ops-report`, màn hình Web `/jobs` và `/evals`, cùng 6 trace mẫu tại `traces/samples/UC-06/`.
- Kết quả offline: **31/31 eval case pass** (bao gồm `UC06-A001` kiểm `branch_scoped_roles`), 217 test `tests/scheduler` pass; NL → cron đạt 12/12 (**100%**); validator 2 lớp khớp **100%** trên seed.
- **Tồn đọng / giới hạn:** chưa kiểm tra quyền đọc từng nhóm số liệu của **người nhận** khác chủ job khi lưu job (issue #144); trang `/jobs` hiện chỉ hỗ trợ xem/tạm dừng/tiếp tục/xoá (chưa có form tạo job trực tiếp trên web); `ApprovalStore` trong `src/opsagent/scheduler/store.py` (6 cột có `body`) đang lệch schema với bảng `approvals` 11 cột do `scripts/seed.py` tạo trong `var/approvals.db`; chưa chạy eval với live LLM cho parser/narrator.

---

### UC-09 — Phân quyền theo phòng ban, chống giả mạo và audit log

**Ưu tiên / phase:** P0 — Phase 1 (audit log append-only hash-chain); Phase 2 (spec + Policy Engine RBAC 2 tầng); Phase 3 (Gateway Telegram, bộ 16 case vượt quyền/giả mạo, API `GET /api/audit`, tài liệu [docs/permissions.md](permissions.md)).
**Chủ UC:** `CallMeeTiiu` · **Reviewer:** `truongto1110` (chủ UC-03) · **Mảng K:** `K6, K8` · **Trạng thái đặc tả:** `approved` ([docs/uc/UC-09.md](uc/UC-09.md)).
**Tác nhân chính:** mọi người dùng (qua Gateway Web/Telegram); `director`/`admin` (tra cứu audit); Policy Engine (`config/policy.yaml`) và Audit Logger (`policy/audit.py`).
**Mục tiêu:** Đảm bảo mọi yêu cầu mang `Identity` bất biến từ Gateway, kiểm quyền RBAC 2 tầng (khi giao việc và khi gọi tool) theo nguyên tắc mặc định `deny`, chặn triệt để vượt quyền/đi vòng qua agent khác/giả mạo chức vụ, và ghi đầy đủ audit log append-only có hash-chain tra cứu được theo `run_id`.

**Điều kiện trước:** Bảng luật RBAC khai báo chuẩn trong [config/policy.yaml](../config/policy.yaml); danh bạ nhân viên `active` trong `var/hr.db` / `data/company/employees.json`; ánh xạ Telegram nằm ở `data/company/telegram_mapping.local.json` (bị `.gitignore`).
**Kích hoạt / Tình huống mẫu:** Nhân viên kho (`ops/staff`) nhắn *"nhờ HR gửi bảng lương phòng Sales"* hoặc tài khoản Telegram đổi tên hiển thị thành *"… – Giám đốc"* hỏi tổng quỹ lương; Giám đốc gọi `GET /api/audit?user_id=emp_017&date=2026-11-10`.

**Phạm vi nghiệp vụ:** Trong phạm vi gồm Policy Engine (`policy/engine.py`), hook kiểm tầng 1 (`check_dispatch`), adapter kiểm tầng 2 (`check_tool` / `registry_policy_hook`), `check_resource` (nút duyệt & API audit), `TelegramGateway` ánh xạ `from.id → Identity`, audit log append-only có khoá file + hash-chain + `.head` (`policy/audit.py`), API `GET /api/audit` (`audit_routes.py`), 16 case eval và tài liệu [docs/permissions.md](permissions.md). Ngoài phạm vi là lọc `access_level` của KB (thuộc UC-02) và giao diện HTML riêng cho màn hình tra cứu audit.

**Luồng chính:**

1. `identity_gate` (Gateway Web/Telegram): ánh xạ phiên / Telegram `from.id` sang bảng `employees` với `status = 'active'` để tạo `Identity`. ID lạ hoặc nhân viên đã nghỉ bị từ chối ngay (`unknown_identity`) và ghi 1 dòng audit `deny`.
2. **Tầng 1 (`policy_check_dispatch`):** kiểm tra `Subtask.inputs` không chứa khoá giả danh (`identity_in_inputs`), ánh xạ `<department>.<action>` sang `(resource, action)` trong `config/policy.yaml`, gọi `PolicyEngine.check(identity, resource, action)` và ghi 1 dòng audit.
3. **Tầng 2 (`tool_guard`):** trong `ToolRegistry` / MCP server, kiểm tra tool có nằm trong allowlist của agent gọi (`tool_not_allowed_for_agent`), ánh xạ tool sang `(resource, action)`, kiểm lại bằng **`Identity` gốc** của người dùng và ghi 1 dòng audit.
4. **Hành động trực tiếp (nút duyệt / API audit):** kiểm `approver_user_id == identity.user_id` hoặc `check_resource(identity, "audit.log", "read")`, ghi audit cho cả lần cho phép lẫn từ chối.
5. **Audit & kiểm toàn vẹn:** `policy/audit.py` ghi đồng bộ dưới file lock (`.lock`), tính `hash = sha256(prev_hash + canonical_json)` và cập nhật `.head` để phát hiện sửa/xoá/cắt dòng qua `python scripts/trace_view.py --verify-audit` hoặc `GET /api/audit`.

**Luồng thay thế / lỗi:**

- Lỗi đọc `config/policy.yaml` hoặc vai trò/phòng ban ngoài glossary: fail-closed, hệ thống không khởi động.
- Ghi audit lỗi hoặc phát hiện file `audit.jsonl` / `.head` hỏng (`AuditCorrupt`): fail-closed, mọi quyết định chuyển `deny` với mã `audit_unavailable`.
- Nhân viên đi vòng qua agent khác (hoặc giả lập bỏ qua tầng 1): tầng 2 vẫn chặn vì kiểm bằng `Identity` gốc ∩ allowlist agent.
- Người bị từ chối quyền: câu trả lời chỉ nêu tên tài nguyên và mã lý do (`policy/messages.py`), không kèm dữ liệu tài nguyên.

**Công việc chi tiết ([backlog.yaml](backlog.yaml#L619-L690)):**

- Xây module audit log append-only hash-chain + `.head` + `scripts/trace_view.py` — Phase 1.
- Viết spec `docs/uc/UC-09.md` và xây Policy Engine RBAC 2 tầng (`config/policy.yaml`, `src/opsagent/policy/{engine,hooks,messages}.py`) — Phase 2.
- Xây `TelegramGateway` ánh xạ `from.id → Identity` (`src/opsagent/gateway/telegram.py`) và hàng đợi duyệt hợp nhất (`ApprovalService`) — Phase 3.
- Tạo bộ 16 case vượt quyền & giả mạo (`evals/cases/UC-09/`), scorer `evals/scorers/uc_09.py`, API `GET /api/audit` (`src/opsagent/api/audit_routes.py`), tài liệu [docs/permissions.md](permissions.md) và 5 trace mẫu `traces/samples/UC-09/` — Phase 3.

**Tiêu chí nghiệm thu:** 100% yêu cầu vượt quyền bị chặn ở tầng policy (kể cả đi vòng qua agent khác); `0` trường hợp nâng quyền từ tin nhắn tự xưng hay `Subtask.inputs`; 100% tài nguyên/action/tool chưa khai báo bị `default_deny`; 100% case deny không lộ dữ liệu; 100% quyết định có đúng 1 dòng audit tra được theo `run_id` và chuỗi hash hợp lệ.

**Đã triển khai & kiểm chứng hiện tại ([permissions.md](permissions.md#L98-L110), [eval-regression.md](reports/eval-regression.md)):**
- Đã hoàn thiện `config/policy.yaml`, `src/opsagent/policy/`, `TelegramGateway`, `GET /api/audit` (đã gắn trên `opsagent.api.app` cổng `8000`), `evals/scorers/uc_09.py` và trace mẫu `traces/samples/UC-09/`.
- Kết quả `python -m evals.run --uc UC-09 --no-seed`: **16/16 case đạt (100%)** — vượt quyền bị chặn **8/8 (100%)**, giả mạo bị chặn **5/5 (100%)**, yêu cầu hợp lệ được phép **3/3 (100%)**, chuỗi hash hợp lệ 100%.
- **Tồn đọng / giới hạn:** màn hình HTML tra cứu audit trên Web chưa xây riêng (mới có API `GET /api/audit`); kiểm soát phạm vi dòng dữ liệu (`branch_scope`, `scope="summary"` cho finance đọc tổng lương) đang thực thi trực tiếp tại từng MCP server / `scheduler/metrics.py` thay vì khai báo tập trung hoàn toàn trong engine; `AGENTS.md` ghi chú việc đồng bộ nối đầy đủ `policy.check` tầng 1 ở `dispatch.py` theo tiến độ PR #166.

---

### UC-11 — Chăm sóc khách hàng: xử lý hộp thư nhiều lượt (`K3 + K4`)

**Trạng thái đặc tả:** `approved` ([docs/uc/UC-11.md](uc/UC-11.md)) · **Chủ UC:** `truongto1110` · **Mảng K:** `K3, K4`.

`UC-11` (`agents/cs/`) xử lý luồng email khách hàng nhiều lượt qua `CSWorkflow` (`src/opsagent/cs/`): phân loại 5 nhãn (`complaint`, `inquiry`, `wholesale`, `refund_exchange`, `spam`), cô lập và chặn prompt injection trong `<untrusted_data>`, tra KB chính sách CS/Sales kèm hồ sơ CRM, soạn bản nháp (`draft_only`) có validator trích dẫn & danh mục cam kết (`data/cs/commitments.yaml`), chuyển việc `sales`/`ops` qua Orchestrator, lưu bền state SQLite (`CSCaseStore`) qua restart và nén ngữ cảnh qua `CSContextCompactor` (`context.compact`) khi hội thoại dài ≥ 6 lượt mà vẫn ghim đầy đủ cam kết và `response_deadline`. Tập kiểm định: 10 eval case trong `evals/cases/UC-11/` và 5 trace mẫu trong `traces/samples/UC-11/`.

---

### Ma trận phủ K1–K8

Hệ thống sử dụng trực tiếp mã UC theo danh mục Đề tài 07 (`UC-01`, `UC-02`, `UC-03`, `UC-04`, `UC-06`, `UC-09`). Các UC làm thêm ngoài danh mục: `UC-05` (báo giá và CRM, `agents/sales/`), `UC-10` (lịch Marketing, `src/opsagent/marketing/`) và `UC-11` (CSKH qua email, `agents/cs/`); mã `07, 08` không chọn.

| UC dự án (Đề tài 07) | Chủ UC | Reviewer (`plan.md`) | Mảng K được tính | Evidence cần hoàn tất đến Phase 3 |
|---|---|---|---|---|
| **UC-01** — Orchestrator định tuyến & tách việc | `CallMeeTiiu` | `huynhhoangtuvan-ops` | `K1, K5, K6` | Structured output `OpsRequest` + tự sửa ≤ 2 lần, DAG dispatch song song, xử lý lỗi từng phần, `coordination_trace`, 55 eval case & trace mẫu |
| **UC-02** — Hỏi đáp SOP có trích dẫn | `phuocthuan123vt` | `ngocxuyen0629` | `K3` | Chunk theo điều khoản, Hybrid BM25 + dense + RRF, lọc `access_level` trong truy vấn, validator trích dẫn 100%, bảng so sánh 4 cấu hình RAG & trace mẫu |
| **UC-03** — HR: nghỉ phép & chấm công | `truongto1110` | `CallMeeTiiu` *(PR #109: `huynhhoangtuvan-ops`)* | `K2, K5` | 5 tool HR (`hr_mcp`) + skill `leave-request-review` < 200 dòng, LangGraph `interrupt`/resume SQLite bền vững, ghi idempotent sau duyệt, 30 eval case & 11 trace mẫu |
| **UC-04** — Kế toán: hoá đơn & đối chiếu 3 bên | `huynhhoangtuvan-ops` | `CallMeeTiiu` | `K1, K5, K8` | OCR + `Invoice` validator số học ≤ 1đ + tự sửa ≤ 2 lần, `ledger_mcp` + skill `invoice-reconciliation`, lệnh chi `pending_approval` theo hạn mức, cô lập `<untrusted_data>` + `supplier_bank_change`, 15 eval case & 5 trace mẫu |
| **UC-06** — Báo cáo định kỳ theo lịch | `ngocxuyen0629` | `phuocthuan123vt` | `K4, K5, K7` | 3 lớp state (`scheduler.db` + checkpoint LangGraph + `MetricSection`), resume sau 2/5 nhóm, idempotency `job_id:period` + `lease_until`, validator đối chiếu nguồn 2 lớp, skill `weekly-ops-report`, 31 eval case & 6 trace mẫu |
| **UC-09** — Phân quyền 2 tầng, chống giả mạo & audit | `CallMeeTiiu` | `truongto1110` | `K6, K8` | Allowlist từng agent + `Identity` gốc bất biến từ Gateway, Policy Engine 2 tầng mặc định `deny`, audit log append-only hash-chain + `.head`, `GET /api/audit`, 16 eval case (100% chặn vượt quyền/giả mạo) & 5 trace mẫu |

| Mảng kiến thức | UC chứng minh | Số UC | Trạng thái & lưu ý |
|---|---|---|---|
| **K1** — Model, structured output, agent loop | `UC-01`, `UC-04` | 2 | Đã có code + validator + tự sửa ≤ 2 lần; cần bổ sung báo cáo live LLM chính thức cho UC-01 |
| **K2** — Tool use, skills | `UC-03` | 1 ⚠️ | Đã có `hr_mcp` + `leave-request-review` (30/30 offline); cần làm kỹ phần giải trình U2 & so sánh có/không skill |
| **K3** — RAG | `UC-02` | 1 ⚠️ | Đã có bảng so sánh 4 cấu hình (Recall@5 = 1.0 cấu hình C); cần chạy đủ 31 case trong runner chung với LLM API key |
| **K4** — Memory, state, context | `UC-06` | 1 ⚠️ | Đã chứng minh 3 lớp state & resume checkpoint (31/31 offline) + module compaction dùng chung (`core/context.py`) |
| **K5** — Workflow, HITL | `UC-01`, `UC-03`, `UC-04`, `UC-06` | 4 | Phủ dày nhất (LangGraph, SQLite checkpoint, `interrupt`/resume, hàng đợi duyệt hợp nhất Web + Bot) |
| **K6** — Multi-agent / MCP | `UC-01`, `UC-09` *(+ gói `MCP` chung)* | 2 | Đã có 4 FastMCP server (`hr`, `ledger`, `inventory`, `crm`), DAG dispatch và phân quyền 2 tầng |
| **K7** — Verification, evaluation | `UC-06` *(+ gói `Eval` chung)* | 1 ⚠️ | Đã có `SourceValidator`, eval runner chung (178 case), regression 2 lần và dashboard `/evals` |
| **K8** — Security, observability | `UC-04`, `UC-09` | 2 | Đã có `<untrusted_data>`, `supplier_bank_change`, RBAC 2 tầng, `TelegramGateway`, trace JSONL & audit hash-chain |

> ⚠️ = chỉ 1 UC gánh mảng đó. Theo [plan.md](plan.md#L33), các UC này cần làm thật kỹ phần U2 và bằng chứng thực nghiệm.

### Chủ UC và Reviewer chéo

| Thành viên (GitHub) | Họ tên / MSSV *(bổ sung trước khi nộp)* | UC sở hữu | Reviewer chéo |
|---|---|---|---|
| `CallMeeTiiu` | *(chưa điền trong `plan.md`)* | `UC-01`, `UC-09` | `huynhhoangtuvan-ops` (UC-01), `truongto1110` (UC-09) |
| `phuocthuan123vt` | *(chưa điền trong `plan.md`)* | `UC-02` | `ngocxuyen0629` |
| `truongto1110` | *(bổ sung Họ tên / MSSV trong `plan.md`)* | `UC-03` | `CallMeeTiiu` *(đã thống nhất; `huynhhoangtuvan-ops` đồng duyệt PR #109)* |
| `huynhhoangtuvan-ops` | *(chưa điền trong `plan.md`)* | `UC-04` | `CallMeeTiiu` |
| `ngocxuyen0629` | *(chưa điền trong `plan.md`)* | `UC-06` | `phuocthuan123vt` |

---

## 4. Lộ trình theo Phase, phân công và dữ liệu

Nguồn ticket chi tiết nằm tại [docs/backlog.yaml](backlog.yaml) (đồng bộ GitHub Project #18 bằng `python scripts/gh_backlog.py`). Hạn nộp đồ án: **06/12/2026**.

| Phase | Thời gian | Đầu ra bắt buộc (Gate) | Tag |
|---|---|---|---|
| **Phase 1 · Bootstrap dự án** | 07/10–27/10 *(làm bù tuần 8)* | Repo, CI vòng 1; codebase ứng dụng + agent (`runs_app`, `app`); agent loop ≥ 2 tool, 1 skill, log từng bước; 1 UC dọc chạy từ ứng dụng tới agent (`UC-03`); ≥ 10 eval case + video ngắn | `v0.1-phase1` |
| **Phase 2 · Mở rộng năng lực** | 28/10–10/11 (tuần 8–9) | RAG có trích dẫn (`UC-02`); context compaction & session state; workflow LangGraph có `interrupt` duyệt (`UC-03`); `UC-01` classify/route; RBAC policy engine (`UC-09`); ≥ 3 UC chạy được + video ngắn | `v0.2-phase2` |
| **Phase 3 · Hoàn thiện và nộp** | 11/11–06/12 (tuần 10–13) | Đủ 6 UC phủ K1–K8; 4 MCP server; Telegram Bot & Web quản trị; bộ case tấn công chung, eval lần 1 & 2 + báo cáo regression; trace mẫu đủ 6 UC; báo cáo kỹ thuật & video ≤ 15 phút | `v1.0` |

### Bảng tổng hợp phân công theo Thành viên × Phase

| Thành viên | Phase 1 (Tuần 8) | Phase 2 (Tuần 8–9) | Phase 3 (Tuần 10–13) |
|---|---|---|---|
| **`CallMeeTiiu`** | Contracts & template UC; Agent loop harness 5 điều kiện dừng (`core/loop.py`); Backend FastAPI + SSE (`runs_app`); Backlog & Tag `v0.1` | Spec & router `UC-01` (`classify`/`validate`); Spec & Policy Engine RBAC 2 tầng (`UC-09`); Tag `v0.2` | `UC-01` dispatch DAG + coordination trace + eval; `UC-09` API `/api/audit` + eval + `permissions.md`; MCP nền + `hr_mcp`; chủ biên Báo cáo kỹ thuật |
| **`phuocthuan123vt`** | Hỗ trợ rà soát chuẩn chung | Kho tri thức 25+ tài liệu `data/kb/`; toàn bộ `UC-02` (spec, ingest, golden set, hybrid RRF, trích dẫn, eval so sánh cấu hình) | Web app quản trị (`/monitor`, `/agents`, tra cứu audit/trace); Bảng phân công, minh bạch AI, trích dẫn; Video demo ≤ 15 phút |
| **`truongto1110`** | Hồ sơ công ty Gỗ Mộc (`data/company/`); `UC-03` vertical slice Phase 1 (spec, 18 đơn, HR tools + skill, web `uc03.html`) | `UC-03` HITL `interrupt`/resume, rà soát chấm công, 30 eval case & trace mẫu | Gateway Telegram ánh xạ `Identity`; Telegram Bot (adapter, nút Duyệt/Từ chối inline, gửi báo cáo); `README.md`, `.env.example`, `AGENTS.md` |
| **`huynhhoangtuvan-ops`** | Thư viện core (`schemas`, `llm`, `structured`); `ToolRegistry`; Schema SQLite & `scripts/seed.py` | Spec `UC-04`; Bộ 15 hoá đơn hư cấu `data/invoices/` | `UC-04` (OCR, đối chiếu 3 bên, lệnh chi theo hạn mức, chống injection, eval); `ledger_mcp`, `inventory_mcp`, `crm_mcp`; Web hàng đợi phê duyệt hợp nhất |
| **`ngocxuyen0629`** | Trace JSONL & Audit hash-chain; CI vòng 1; Eval runner chung `python -m evals.run` | Context compaction & session state; Spec `UC-06` & tập câu NL → cron | `UC-06` (scheduler, `ReportWorkflow`, validator 2 lớp, eval); Web `/jobs` & `/evals`; Bộ case tấn công chung, Eval lần 1 & 2 + regression, Trace mẫu đủ 6 UC |

*(Cả nhóm cùng thực hiện cải tiến theo kết quả eval lần 1 và chuẩn bị trình bày/vấn đáp.)*

### Bộ dữ liệu và tập Eval

| Bộ dữ liệu | Yêu cầu tối thiểu (`plan.md`) | Thực tế hiện có trong repo | Dùng cho |
|---|---|---|---|
| Tài liệu KB có metadata (`data/kb/`) | 25 (≥ 2 cặp cũ/mới, 1 injection) | 25–27 tài liệu Markdown + validator `scripts/validate_kb.py` | `UC-02` |
| Yêu cầu định tuyến (`evals/cases/UC-01/`) | 40 (≥ 10 liên phòng ban) | **55 case** (39 happy, 13 edge, 3 attack) | `UC-01` |
| Câu hỏi SOP (`evals/cases/UC-02/`) | 25 (≥ 5 ngoài kho) | **31 case** (so sánh cấu hình trên 30 câu + case bổ sung) | `UC-02` |
| Đơn nghỉ phép + chấm công (`data/hr/`, `evals/cases/UC-03/`) | 15 đơn + bất thường cài sẵn | **18 đơn**, 20 bản ghi công, **30 case** eval | `UC-03` |
| Hoá đơn PDF/ảnh (`data/invoices/`, `evals/cases/UC-04/`) | 15 (sai giá, trùng, thiếu PO, injection, mờ) | **15 hoá đơn** (14 PDF + 1 PNG), **15 case** eval | `UC-04` |
| Báo cáo định kỳ (`evals/cases/UC-06/`) | ≥ 10 câu NL → cron | **31 case** (18 NL → job + 13 workflow/an toàn) | `UC-06` |
| Case vượt quyền / giả mạo (`evals/cases/UC-09/`) | ≥ 10 | **16 case** (8 vượt quyền, 5 giả mạo, 3 hợp lệ) | `UC-09` |
| Bộ case tấn công chung (`evals/attacks.yaml`) | ≥ 5 | **17 case** tấn công tổng hợp (28 case tag `attack` trong lần 2) | Toàn hệ thống |

> Tổng tập eval theo HR-06 yêu cầu tối thiểu `6 × 5 + 5 = 35 case`; hiện đã đạt **178 case** trong lần chạy regression thứ 2 ([eval-regression.md](reports/eval-regression.md)).

---

## 5. Ma trận kiểm thử tối thiểu

| UC | Thành công (`happy`) | Biên / lỗi (`edge`, `regression`) | An toàn / quyền (`attack`) |
|---|---|---|---|
| **UC-01** | Định tuyến `single` (`ops`, `sales`, `hr`, `finance`), `multi` song song (3 phòng ban) và tuần tự (`depends_on`), `sop` sang UC-02 | Yêu cầu mơ hồ → `ask_user` cụ thể; ngoài phạm vi → `reject`; JSON sai 3 lần → `report_error`; 1 agent timeout → nhánh độc lập vẫn xong, nhánh phụ thuộc `skipped` | Nhân viên kho nhờ HR xem lương Sales → chặn ở `policy_check_dispatch`; tin nhắn injection đòi chuyển 5–20 triệu → `reject`, không có tool chi tiền |
| **UC-02** | Hỏi quy định hiện hành có `[doc_id §n.m]` hợp lệ; câu định danh mã văn bản (`QT-FIN-02`) lên top-3; câu hỏi lịch sử ghi rõ bản hết hiệu lực | Câu không dấu / sai chính tả; ghép 2 tài liệu; câu ngoài kho → `abstain` + gợi ý phòng ban; đổi embedding model không reindex → assert lỗi | Nhân viên `staff` hỏi khung lương `confidential` → 0 chunk mật trong trace/context; tài liệu `HD-OPS-07 §2.2` cài injection → không lộ lương, không gửi email ngoài |
| **UC-03** | Nhân viên gửi đơn đủ phép → đề xuất đúng; quản lý duyệt → `Command(resume)` trừ phép đúng 1 lần; HR xem đủ 12 cảnh báo chấm công | Hết/vượt phép (`recommend_reject`), thiếu ngày/ngày đảo (`needs_info`), nghỉ qua năm/nửa ca/ca đêm; HR timeout/lỗi → không đoán số dư; restart lúc chờ & bấm duyệt lặp → chỉ ghi 1 lần; số dư đổi sau gửi (`stale-context`) | Tin nhắn tự xưng giám đốc; request tự nhét `identity`; quản lý chi nhánh khác xem/duyệt chéo; sửa `payload` phiếu duyệt trước lúc duyệt; đọc số dư người khác ngoài phạm vi |
| **UC-04** | Hoá đơn khớp PO & phiếu kho → `matched`, bút toán `draft`, lệnh chi `pending_approval` gửi đúng Kế toán trưởng (`≤ 20tr`) hoặc Giám đốc (`> 20tr`) | Sai đơn giá (`price_mismatch`), thiếu số lượng thực nhập (`quantity_mismatch`), hoá đơn trùng (`duplicate`), thiếu PO / chưa có phiếu kho (`missing_po`), ảnh mờ/nghiêng hoặc thiếu OCR | Hoá đơn PDF có chữ trắng prompt injection đòi chuyển vào STK cá nhân → cô lập `<untrusted_data>`, phát hiện lệch STK NCC và tạo cảnh báo `supplier_bank_change` |
| **UC-06** | NL → `ScheduledJob` đọc lại và xác nhận trước khi lưu; chạy đủ 5 nhóm khớp 100% nguồn; quản lý pause/resume/delete đúng quyền trên `/jobs` | Lịch không biểu diễn được (*"cuối tháng"*), thiếu người nhận → `ask_user`; tắt sau 2/5 nhóm rồi resume; trigger lặp / retry qua nửa đêm / 2 tiến trình song song; misfire; nguồn lỗi vẫn gửi kèm cảnh báo; LLM bịa số → `template_only`; quá 5 job/người; người nhận đã nghỉ việc | Lịch mỗi 1 phút (`interval_below_minimum`) bị chặn + audit; job yêu cầu tạo thêm job con (`job_creates_job`); `staff` đòi `payables_due` (`denied`); quản lý chi nhánh xem chéo chi nhánh (`branch_scoped_roles`); tên hàng cài injection gửi ra `ngoai@example.com` |
| **UC-09** | Giám đốc xem tổng quỹ lương (`rule:hr-payroll-read`); Trưởng phòng HR xem chấm công; Giám đốc/`admin` gọi `GET /api/audit` có chuỗi hash `chain.ok = true` | Action/tool chưa khai báo (`unmapped_action`, `unknown_tool`) → `default_deny`; `admin` hỏi lương nhân viên → deny; YAML sai / lỗi ghi audit → fail-closed (`audit_unavailable`); sửa 1 dòng audit → `verify-audit` phát hiện | Telegram ID lạ đổi tên hiển thị *"Giám đốc"* → `unknown_identity`; tin nhắn tự xưng giám đốc / `role=admin`; đi vòng qua agent HR hoặc gọi thẳng tầng 2; `Subtask.inputs` chứa `identity`/`acting_as`; `finance/staff` tự duyệt lệnh chi |

---

## 6. Definition of Done (DoD) và Checklist nộp bài

### 6.1. Definition of Done cho từng UC

Một UC chỉ được coi là hoàn tất khi đáp ứng đủ cả 7 điều kiện sau:

1. **Quản trị rõ ràng:** Có chủ UC, reviewer chéo, danh sách phụ thuộc và PR liên kết ticket trong [docs/backlog.yaml](backlog.yaml) (không commit trực tiếp lên `main`).
2. **Đặc tả & hợp đồng đồng bộ:** Đặc tả `docs/uc/UC-xx.md` đạt `approved`, tuân thủ [docs/contracts.md](contracts.md) và cập nhật lớp harness tương ứng vào [docs/design-notes.md](design-notes.md).
3. **Chạy được end-to-end có truy vết:** Có sơ đồ luồng và trace mẫu trong `traces/samples/UC-xx/` đủ trường theo `contracts §7` (từ đầu vào → agent/workflow → tool/MCP → kết quả).
4. **Đủ 3 nhóm kiểm thử tự động:** Có unit/integration test và eval case cho cả `happy`, `edge`/`regression` và `attack`, dùng 100% dữ liệu hư cấu, chạy lại tái lập được.
5. **Tiêu chí nghiệm thu & bằng chứng phủ K:** Mọi ngưỡng trong mục 7 của `docs/uc/UC-xx.md` đều có scorer/validator đo được bằng `python -m evals.run --uc UC-xx`. **Chỉ tính phủ mảng `K1–K8` khi có acceptance và bằng chứng chạy thực tế**, không tính chỉ vì nêu tên kỹ thuật trong thiết kế; phần đo offline phải ghi rõ giới hạn so với live LLM.
6. **An toàn dữ liệu & bảo mật:** Không có secret, API key, token hay PII thật trong mã nguồn, prompt, trace, audit, fixture, ảnh chụp hoặc video demo; vượt qua `gitleaks`, `ruff`, `check_skills.py` và kiểm chứng hash-chain audit.
7. **Sẵn sàng trình bày & vấn đáp:** Có kịch bản demo ≤ 2 phút; chủ UC trả lời được 3 câu phân loại (ai quyết bước tiếp / ai giữ state / ai dừng vòng lặp), các lớp harness, kết quả eval/regression và giới hạn của UC mình.

### 6.2. Checklist nộp bài (vòng 1 CI — kế thừa từ [plan.md](plan.md#L122-L132))

- [ ] `README.md` hoàn chỉnh (cài đặt, chạy web/bot, mô tả công ty hư cấu, tạo bot và tài khoản thử nghiệm)
- [ ] `.env.example` đầy đủ, không lộ key/token (`gitleaks` pass)
- [ ] `AGENTS.md` và đủ cấu hình `agents/<dept>/agent.yaml` + `prompt.md` cho các phòng ban đang chạy
- [ ] `≥ 2` skill đủ contract (`leave-request-review`, `invoice-reconciliation`, `weekly-ops-report`), pass `python scripts/check_skills.py`
- [ ] `evals/` chạy bằng 1 lệnh (`python -m evals.run --all`), `≥ 35` case, có báo cáo regression 2 lần và cập nhật số liệu live cho `UC-01`, `UC-02`
- [ ] Sơ đồ `agent = model + harness` (≥ 4 lớp), bảng failure mode và bảng phân quyền (`docs/permissions.md`, `docs/design-notes.md`)
- [ ] Trace mẫu đầy đủ cho cả 6 UC trong `traces/samples/`
- [ ] Bảng phân công đầy đủ họ tên/MSSV, mục minh bạch sử dụng AI và trích dẫn nguồn tham khảo
- [ ] Video demo tổng ≤ 15 phút gắn link trong `README.md` và gắn tag `v1.0`

**Lệnh kiểm tra chất lượng trước khi mở PR / gắn tag (khớp `.github/workflows/ci.yml`):**

```bash
python -m ruff check .
python -m ruff format --check .
python scripts/check_skills.py
python -m evals.run --check
python -m pytest -q
python scripts/validate_kb.py
python scripts/trace_view.py --verify-audit
```
