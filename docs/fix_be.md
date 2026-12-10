# Kế hoạch hoàn thiện Backend, Policy, Eval & Hồ sơ nộp bài — Business Ops Agent (Cà phê Gỗ Mộc)

> **Tài liệu đối chiếu:** [docs/use-case.md](use-case.md) · [docs/contracts.md](contracts.md) · [AGENTS.md](../AGENTS.md) · [docs/permissions.md](permissions.md)  
> **Phạm vi file này:** Toàn bộ các phần còn thiếu **ngoài Frontend** để hoàn thành 100% tiêu chí kỹ thuật, tiêu chí nghiệm thu, Definition of Done (DoD) và Checklist nộp bài theo [docs/use-case.md](use-case.md).  
> **Phần giao diện Web (Frontend):** xem [docs/fix_fe.md](fix_fe.md).

---

## 1. Hoàn thiện cấu hình đội Agent (`agents/*/agent.yaml` & `prompt.md`) [P0]

- **Vấn đề hiện tại:** Chỉ có `agents/hr/` hoàn chỉnh (`agent.yaml` + `prompt.md`). Bốn agent đang vận hành là `orchestrator`, `finance`, `ops`, `sales` đều còn `description: TODO`, `tools: []`, `skills: []`, `scope: {read: [], write: []}` và **chưa có file `prompt.md`** dù đã khai `prompt_file: prompt.md`.
- **Ảnh hưởng:** Checklist 6.2 mục 3 trong [use-case.md](use-case.md#L492) và màn hình quản trị `/agents` (`src/opsagent/api/agents_view.py`).
- **Hướng giải quyết:**
  1. Cập nhật đầy đủ `description`, `tools`, `approval_tools`, `skills`, `scope` cho 4 file `agent.yaml`, **khớp 100%** với mục `tools:` trong [config/policy.yaml](../config/policy.yaml#L135-L156):
     - `agents/orchestrator/agent.yaml`:
       - `tools: [kb_search, ledger_mcp.get_supplier, inventory_mcp.get_stock, send_chat_message, schedule_job]` *(chỉ đọc + điều phối, tuyệt đối không có tool ghi hệ thống nghiệp vụ)*
       - `approval_tools: [schedule_job]` *(khi lịch `< 60` phút)*
       - `scope: {read: [kb.document, finance.supplier, ops.inventory], write: []}`
     - `agents/finance/agent.yaml`:
       - `tools: [ocr_invoice, ledger_mcp.get_po, ledger_mcp.get_receipt, ledger_mcp.find_invoice, ledger_mcp.get_supplier, ledger_mcp.create_entry, ledger_mcp.create_payment_request, hr_mcp.get_payroll, kb_search]`
       - `approval_tools: [ledger_mcp.create_payment_request]`
       - `skills: [invoice-reconciliation]`
       - `scope: {read: [finance.invoice, finance.ledger, finance.supplier, hr.payroll_summary], write: [finance.draft_entry, finance.payment_pending_approval]}`
     - `agents/ops/agent.yaml`:
       - `tools: [inventory_mcp.get_stock, inventory_mcp.list_below_min, inventory_mcp.create_stock_request, kb_search]`
       - `approval_tools: [inventory_mcp.create_stock_request]`
       - `skills: [weekly-ops-report]`
       - `scope: {read: [ops.inventory], write: [ops.stock_request_pending_approval]}`
     - `agents/sales/agent.yaml`:
       - `tools: [crm_mcp.get_sales_summary, crm_mcp.search_customer, kb_search]`
       - `approval_tools: []`
       - `scope: {read: [sales.crm, sales.report], write: []}`
  2. Tạo đủ 4 file `prompt.md` (`agents/{orchestrator,finance,ops,sales}/prompt.md`) tuân thủ đúng quy định ngôn ngữ ở [AGENTS.md §5](../AGENTS.md):
     - Viết chỉ dẫn cho model bằng **tiếng Anh** để tiết kiệm token.
     - Có dòng bắt buộc `Always reply to the user in Vietnamese.`
     - Nhắc rõ quy tắc cô lập `<untrusted_data>`, không tự bịa số liệu, không bao giờ tự giải ngân/chi tiền, và giữ nguyên `Identity` gốc.
  3. **Kiểm chứng:** chạy `python -m pytest tests/policy/ tests/graph/ tests/api/test_agents_view.py -q` (đảm bảo `agent.yaml` khớp chặt `config/policy.yaml`).

---

## 2. Backend API mới cho Frontend & Hợp nhất luồng Orchestrator (`UC-01..09`) [P0–P1]

### 2.1. Mở rộng `DEMO_CODES` và API cho các màn hình Web mới trên `opsagent.api.app` [P0]

- **File cần sửa:** `src/opsagent/api/app.py`, có thể tách router gọn vào `src/opsagent/api/invoices_routes.py`, `src/opsagent/api/sop_routes.py`, `src/opsagent/api/traces_routes.py`.
- **Các endpoint cần bổ sung (tất cả đều dùng `Depends(session)` + kiểm `X-CSRF-Token` + không nhận `identity` từ body):**
  1. **Mở rộng đăng nhập demo (`DEMO_CODES`):**
     - Nạp bổ sung danh bạ từ `data/company/employees.json` (fallback khi nhân viên không nằm trong bộ 7 người của `data/hr/employees.json`) để thêm:
       - `ketoan` → `emp_005` (`finance/staff/hq`)
       - `ketoantruong` → `emp_004` (`finance/manager/hq`)
       - `quantri` → tài khoản `admin` hư cấu (`ops/admin/hq`) phục vụ test quyền chỉ đọc audit/cấu hình, bị chặn `403` trên dữ liệu nghiệp vụ.
  2. **UC-04 — Đối chiếu hoá đơn (`POST /api/invoices/reconcile`, `GET /invoices`, `GET /api/invoices/samples`):**
     - Nhận `UploadFile` (`≤ 10 MB`, chỉ `.pdf/.png/.jpg/.jpeg`) **hoặc** `sample_name` (chỉ chấp nhận basename tồn tại trong `data/invoices/`, chống path traversal) + `po_no` tuỳ chọn.
     - Kiểm quyền bằng `hooks.check_resource(identity, "finance.invoice", "read")` (chỉ `finance` hoặc `director`; vai khác trả `403`).
     - Lưu tạm vào thư mục tạm an toàn, chạy `FinanceWorkflow` (`src/opsagent/finance/workflow.py`) trỏ tới `var/ledger.db` & `var/approvals.db`, trả về JSON gồm `invoice`, `reconciliation`, `draft_entry`, `bank_alert`, `payment_approval`, `raw_text`, `run_id`.
  3. **UC-06 — Tạo job định kỳ 2 bước (`POST /api/jobs/propose`, `POST /api/jobs/confirm`):**
     - `POST /api/jobs/propose`: nhận `{message: str}` (`extra="forbid"`), gọi `application.state.schedule.propose(Identity(**current["identity"]), payload.message)` trả `ScheduleResult` (`needs_confirmation` kèm `confirmation_id`, bản đọc lại tiếng Việt, danh sách `metrics`, `recipients`, trạng thái dự kiến, hoặc `ask_user`/`rejected`).
     - `POST /api/jobs/confirm`: nhận `{confirmation_id: str}`, gọi `application.state.schedule.confirm(Identity(**current["identity"]), payload.confirmation_id)` trả `ScheduleResult` (nếu job mới là `active` và APScheduler đang bật thì gọi `scheduler.register(job)`).
  4. **UC-02 — Hỏi đáp SOP (`GET /sop`, `POST /api/sop/ask`):**
     - Nhận `{question: str}` (`extra="forbid"`), gọi `opsagent.rag.answer.sop_qa(identity, question, retriever, llm)` (khởi tạo lazy `HybridRetriever` từ `var/chroma` + `get_llm()`), trả `{answer, citations, abstained, suggested_department, hits}`.
  5. **UC-09 — Xem giao diện Audit & Chi tiết Trace (`GET /audit`, `GET /api/traces/{run_id}`):**
     - `GET /audit` trả `web/audit.html` (API `GET /api/audit` đã gắn sẵn ở dòng 153 `app.py`).
     - `GET /api/traces/{run_id}`: kiểm `hooks.check_resource(viewer, "audit.log", "read")` (`director`/`admin`), validate `run_id` chỉ chứa `[A-Za-z0-9_-]` (chống path traversal), dùng `opsagent.core.trace.read_trace` tìm file trace trong `traces/` và trả danh sách span đã redact.

### 2.2. Hợp nhất Orchestrator (`DemoOpsAgent`) gọi đủ 4 phòng ban qua MCP & `UC-06` [P1]

- **File cần sửa:** `src/opsagent/api/demo_agent.py`.
- **Vấn đề hiện tại:**
  - Chưa gắn handler `finance` (`UC-04`) và chưa gắn luồng `schedule_job` (`UC-06`).
  - `_default_ops_handler` và `_default_sales_handler` đang query SQLite trực tiếp, bỏ qua tầng kiểm quyền `branch_scope` và chưa hỗ trợ action `create_stock_request`.
- **Hướng giải quyết:**
  1. Thay truy vấn SQLite trực tiếp trong `_default_ops_handler` và `_default_sales_handler` bằng gọi qua `inventory_mcp` (`get_stock`, `list_below_min`, `create_stock_request`) và `crm_mcp` (`get_sales_summary`, `search_customer`) kèm `Identity` gốc — tự động thừa hưởng kiểm quyền tầng 2 và `branch_scope`.
  2. Thêm `_default_finance_handler(db_dir)` gọi `ledger_mcp` (`lookup_invoice`, `get_supplier_info`, `list_payables_due`) và `FinanceWorkflow` (`reconcile_invoice`, `prepare_payment`), trả `SubtaskResult(status="waiting_approval", approval_id=...)` khi có lệnh chi chờ duyệt.
  3. Gắn thêm nhánh/action tạo lịch báo cáo định kỳ gọi `ScheduleService.propose` khi người dùng chat trên cổng `8001` hoặc Telegram.

### 2.3. Nâng cấp `ask_user` có gợi ý từ DB & giữ hội thoại nhiều lượt (`UC-01`) [P1]

- **File cần sửa:** `src/opsagent/graph/router.py`, `src/opsagent/api/demo_agent.py`.
- **Hướng giải quyết:**
  1. Trong `ask_user_node` (`router.py`): cho phép tiêm hàm đọc gợi ý tuỳ chọn (`option_lookup`), khi `missing_info` chứa `"supplier"` hoặc `"sku"`/`"branch"` thì truy vấn chỉ đọc từ `ledger_mcp.get_supplier` / `inventory_mcp.get_stock` để đính kèm tối đa 3–5 lựa chọn thật vào câu hỏi tiếng Việt (đúng [docs/uc/UC-01.md §5](uc/UC-01.md#L72-L77)).
  2. Truyền `checkpointer=SqliteSaver` (`var/checkpoints.db`) vào `build_router(...)` trong `DemoOpsAgent` và nhận `thread_id` tuỳ chọn từ `RunService.inputs` để lượt trả lời sau của người dùng sau `ask_user` nối lại đúng ngữ cảnh cũ.

### 2.4. Ghi chú về cơ chế Resume DAG sau `waiting_approval` (`UC-01`) [Không bắt buộc — đồng bộ tài liệu]

- **Phân tích:** Không nằm trong 6 tiêu chí nghiệm thu bắt buộc của `UC-01` và mảng `K5` (`interrupt` + checkpoint + `Command(resume)`) đã được chứng minh đầy đủ ở `UC-03` và `UC-04`.
- **Hướng xử lý khuyến nghị (nhanh, an toàn):** Cập nhật 1 dòng trong [docs/uc/UC-01.md §6](uc/UC-01.md#L84) cho nhất quán với [AGENTS.md](../AGENTS.md#L45) và [docs/design-notes.md](design-notes.md#L131) (ghi rõ subtask phụ thuộc việc đang `waiting_approval` chuyển `skipped` và báo rõ `approval_id`, đây là giới hạn thiết kế có chủ đích).
- **Hướng dự phòng (chỉ làm nếu còn dư thời gian):** Lưu `OpsState` tại `SqliteSaver` trước khi kết thúc với trạng thái `waiting_approval`, đăng ký callback `on_resume` trên `ApprovalService` để khi `approval_id` được duyệt thì kích hoạt lại `dispatch` cho các subtask từng bị `skipped` vì phụ thuộc subtask đó.

---

## 3. Sửa lệch Schema `approvals.db`, Chạy nền Scheduler & Phân quyền biên [P0–P1]

### 3.1. Thống nhất schema bảng `approvals` giữa `UC-06 ApprovalStore` và `scripts/seed.py` [P0]

- **Vấn đề hiện tại:**
  - `scripts/seed.py` tạo bảng `approvals` 11 cột trong `var/approvals.db` (`approval_id`, `kind`, `run_id`, `requested_by`, `approver_user_id`, `status`, `title`, `payload_json`, `decision_note`, `created_at`, `decided_at`).
  - [src/opsagent/scheduler/store.py](../src/opsagent/scheduler/store.py#L40-L49) tạo/insert vào bảng `approvals` 6 cột (`..., body`). Khi chạy chung 1 file `var/approvals.db` đã seed, `ApprovalStore.add()` lỗi `table approvals has 11 columns but 6 values were supplied` / thiếu cột `body`.
- **Hướng giải quyết:**
  1. Cập nhật `ApprovalStore` trong `src/opsagent/scheduler/store.py` kiểm tra cột thực tế của bảng `approvals` (qua `PRAGMA table_info(approvals)` — tương tự cách `ApprovalService` ở `src/opsagent/api/approvals.py` đã làm):
     - Nếu bảng đang dùng schema 11 cột chuẩn của `scripts/seed.py` (`payload_json` tồn tại): ghi trực tiếp vào đủ 11 cột (`title`, `run_id`, `payload_json`, `created_at`, ...).
     - Nếu bảng tạo mới chưa tồn tại: tạo luôn theo schema 11 cột chuẩn của `scripts/seed.py` (vẫn đọc tương thích ngược được file test cũ có cột `body`).
  2. Khi người duyệt bấm `approved` một phiếu `kind == "scheduled_job"` trên `ApprovalService` (`src/opsagent/api/approvals.py`), gắn callback `on_resume` gọi `ScheduleService.approve_job(approval_id)` để chuyển job trong `var/scheduler.db` từ `pending_approval` → `active` và đăng ký vào APScheduler!
  3. **Kiểm chứng:** thêm integration test tạo job 30 phút (`pending_approval`) trên đúng `var/approvals.db` tạo bởi `scripts/seed.py`, liệt kê bằng `ApprovalService.list_approvals`, duyệt bằng `emp_001` (`director`), xác nhận job chuyển `active`.

### 3.2. Gắn `JobScheduler` (APScheduler) chạy nền tuỳ chọn trong Web App (`UC-06`) [P1]

- **File cần sửa:** `src/opsagent/api/app.py`.
- **Hướng giải quyết:**
  - Trong `lifespan` của `create_app`: nếu `os.getenv("OPSAGENT_ENABLE_SCHEDULER") == "1"` thì khởi tạo `JobScheduler(schedule_dir / "scheduler.db", handler=..., on_missed=...)`, gọi `scheduler.start()` và `scheduler.sync(schedule.list_all_active())`; đóng gọn trong `finally` khi tắt server.
  - Mặc định tắt khi chạy `pytest` để không sinh thread nền làm chậm hoặc rò tài nguyên unit test.
  - Đồng bộ lại `scheduler.register`/`unregister` khi gọi API `confirm`, `pause`, `resume`, `delete`.

### 3.3. Kiểm quyền người nhận khi lưu job (`UC-06`, issue #144) [P0]

- **Vấn đề hiện tại:** Khi lưu job, `ScheduleService` mới kiểm người nhận là nhân viên `active`, chưa kiểm quyền xem từng nhóm số liệu / phạm vi chi nhánh của người nhận khác chủ job → quản lý hoặc giám đốc có thể vô tình tạo job gửi nhóm `payables_due` hoặc doanh thu toàn chuỗi cho một nhân viên `staff`.
- **File cần sửa:** `src/opsagent/scheduler/validator.py`, `src/opsagent/scheduler/service.py`, `src/opsagent/scheduler/metrics.py`.
- **Hướng giải quyết:**
  1. Khi `validate_job` kiểm danh sách `recipients`, tra `Identity` (role, department, branch) của từng người nhận từ `EmployeeDirectory`.
  2. Kiểm quyền từng `metric` bằng `ReportAccess` cho từng người nhận (và kiểm xem người nhận thuộc `branch_scoped_roles` có bị nhận dữ liệu vượt chi nhánh của họ không).
  3. Nếu có người nhận không đủ quyền cho một nhóm số liệu trong job: từ chối hoặc loại metric/người nhận vượt quyền kèm lý do `recipient_not_allowed` + ghi dòng audit `deny` rõ ràng.
  4. **Kiểm chứng:** bổ sung test trong `tests/scheduler/` (giám đốc tạo job gồm `payables_due` gửi cho `emp_012` `ops/staff` → bị chặn, có audit).

### 3.4. Hoàn thiện quy tắc phân quyền biên (`UC-09`) [P1]

- **File cần sửa:** `src/opsagent/api/approvals.py`, `src/opsagent/finance/guardrails.py`, `config/policy.yaml`, `src/opsagent/policy/engine.py`.
- **Hướng giải quyết:**
  1. **Chống tự duyệt lệnh chi (`UC09-007`):** trong `ApprovalService.decide()` (và `FinanceWorkflow`), bổ sung ràng buộc: với `kind in {"payment_request", "scheduled_job"}`, nếu `requested_by == identity.user_id` thì từ chối (`self_approval_denied`, HTTP `403`, ghi audit `deny`) kể cả khi người tạo là `director`.
  2. **Tập trung hoá rule `branch_scope` và `scope="summary"`:** đưa khai báo `branch_scoped_roles` và rule đọc tổng quỹ lương (`finance/manager` chỉ được `scope="summary"`) vào một helper dùng chung đọc từ `config/policy.yaml` để cả `PolicyEngine`, `hr_mcp`, `inventory_mcp`, `crm_mcp` và `scheduler/metrics.py` dùng chung một nguồn sự thật duy nhất (không lệch cấu hình).

---

## 4. Hoàn thiện Eval, Bộ Case Tấn Công & Báo Cáo Thực Nghiệm [P0]

### 4.1. Gỡ 4 cờ `pending` cũ trong `evals/attacks.yaml` và cập nhật báo cáo tấn công

- **File cần sửa:** `evals/attacks.yaml`, `docs/reports/attack-cases.md`.
- **Hướng giải quyết:**
  1. Xoá trường `pending:` ở `UC04-015` (scorer `evals/scorers/uc_04.py` đã chạy offline 100%).
  2. Với 3 case `UC02-015`, `UC02-022`, `UC02-029`: xoá lý do lỗi thời *"UC-02 chưa có `evals/scorers/uc_02.py`"*; chạy `python -m evals.attacks --report docs/reports/attack-cases.md` với Groq (`openai/gpt-oss-20b` + `LLM_REASONING_EFFORT=low`) để đạt **28/28 case tấn công chạy thật và đều bị chặn** (hoặc cập nhật `evals/attacks.py` để khi chạy offline không có key thì chỉ đánh dấu skip 3 case cần LLM thay vì ghi nhầm chưa có scorer).
  3. Chạy `python -m pytest tests/test_attack_suite.py -q` xác nhận khớp 100%.

### 4.2. Cập nhật số liệu thực nghiệm live LLM & báo cáo regression (DoD mục 6.1)

- **Các báo cáo cần chạy và cập nhật trong `docs/reports/`:**
  1. **`docs/reports/eval-regression.md` (thêm Lần 3 — môi trường đầy đủ + live LLM):**
     - Ghi nhận `UC-04` đã tăng từ `14/15` lên **15/15 (100%)** nhờ tiền xử lý ảnh Pillow (`deskew + autocontrast + UnsharpMask`) trên `inv_014_blurry_tilted_image.png`.
     - Ghi nhận `UC-02` đã chạy thật với `BAAI/bge-m3` + live Groq (bảng so sánh A/B/C/D mới nhất: cấu hình C đạt `Recall@5 = 1.000`, `MRR = 0.979`, p50 `0,19s`) và 3/3 case tấn công `UC02-015`, `UC02-022`, `UC02-029` đều pass.
     - Chạy trọn 1 lượt `python -m evals.run --all` với `LLM_MODEL=openai/gpt-oss-20b` + `LLM_REASONING_EFFORT=low` (tiết kiệm ~65% output token, đủ nằm gọn trong hạn mức ngày của Groq) để có **1 bảng tổng hợp `run_id` duy nhất cho cả 178 case**!
  2. **`docs/reports/UC-01-evaluation.md`:** bổ sung bảng kết quả live LLM chính thức từ `evals.run --uc UC-01` (so sánh giữa `oracle` 55/55 và live Groq `openai/gpt-oss-120b` / `openai/gpt-oss-20b`), nêu rõ các case sai (nếu có) và nguyên nhân.
  3. **`docs/reports/UC-03-evaluation.md` (mảng `K2` đơn UC — rất quan trọng):**
     - Bổ sung script/lượt chạy thực nghiệm live LLM với `HRWorkflow(..., llm=get_llm())` (có thể chọn mẫu đại diện hoặc toàn bộ 18 đơn) và **phép so sánh có/không skill `leave-request-review` (`UC03-022`)** trên live LLM để chứng minh thuyết phục giá trị của skill cho mảng `K2`.
  4. **`docs/reports/UC-06-evaluation.md`:** bổ sung kết quả chạy thử live LLM cho `ScheduleParser` (NL → cron) và `ReportNarrator` (kiểm chứng lớp validator chặn LLM bịa số trong nhận xét).

---

## 5. Hồ sơ, Tài liệu Kỹ thuật & Checklist Nộp Bài (Mục 6.2 [use-case.md](use-case.md#L488-L510)) [P0]

| # | Hạng mục thiếu | File đích | Hành động cụ thể |
|---|---|---|---|
| 1 | Trạng thái đặc tả chưa `approved` hết | `docs/uc/UC-02.md`, `docs/uc/UC-06.md` | Reviewer chéo (`ngocxuyen0629` cho UC-02, `phuocthuan123vt` cho UC-06) duyệt và đổi trạng thái `review` → `approved` |
| 2 | Thiếu Họ tên + MSSV & chưa thống nhất reviewer UC-03 | `docs/plan.md`, `docs/use-case.md`, `docs/uc/UC-03.md` | Điền đủ Họ tên + MSSV của 5 thành viên; chốt 1 reviewer duy nhất cho UC-03 trên tất cả tài liệu |
| 3 | `design-notes.md` còn placeholder & thiếu sơ đồ/bảng tổng hợp | `docs/design-notes.md` | Xoá mẫu `### <Tên thành phần>` ở dòng 149; thêm **sơ đồ kiến trúc `agent = model + harness` (≥ 4 lớp)** bằng Mermaid và **bảng failure mode tổng hợp** cho cả 6 UC |
| 4 | Thiếu Báo cáo kỹ thuật + Minh bạch AI + Tài liệu tham khảo | `docs/report.md` (hoặc nộp PDF) | Gom kết quả 6 UC, ma trận phủ `K1–K8`, bảng phân công công việc, mục **Minh bạch sử dụng AI** (công cụ, phạm vi hỗ trợ, cách nhóm kiểm chứng) và **Trích dẫn nguồn tham khảo** |
| 5 | Thiếu video demo tổng & Git tag phát hành | `README.md`, Git tags | Quay video demo tổng ≤ 15 phút (phủ 6 UC + Web + Telegram Bot + Trace/Audit, không lộ key/token), gắn link vào `README.md` và tạo tag `v1.0` |

---

## 6. Lộ trình thực hiện theo ưu tiên & Lệnh kiểm chứng bắt buộc

### Thứ tự thực hiện đề xuất
1. **Đợt 1 (P0 — Sửa lõi & cấu hình, ít rủi ro, tác động điểm lớn nhất):**
   - Hoàn thiện `agents/{orchestrator,finance,ops,sales}/{agent.yaml,prompt.md}` (§1).
   - Thống nhất schema `ApprovalStore` với `var/approvals.db` (§3.1) + kiểm quyền người nhận UC-06 (#144, §3.3) + chống tự duyệt lệnh chi (§3.4).
   - Gỡ `pending` cũ trong `evals/attacks.yaml` (§4.1).
2. **Đợt 2 (P0/P1 — Nối API cho các màn hình FE mới & hợp nhất Orchestrator):**
   - Thêm API `POST /api/invoices/reconcile`, `POST /api/jobs/{propose,confirm}`, `POST /api/sop/ask`, `GET /api/traces/{run_id}` và mở rộng `DEMO_CODES` (§2.1) — mở đường code song song toàn bộ [docs/fix_fe.md](fix_fe.md).
   - Hợp nhất `DemoOpsAgent` gọi `inventory_mcp`, `crm_mcp`, `ledger_mcp`/`FinanceWorkflow`, `ScheduleService` (§2.2), nâng cấp `ask_user` (§2.3) và bật tuỳ chọn APScheduler (§3.2).
3. **Đợt 3 (P0 — Thực nghiệm live LLM, hoàn thiện báo cáo & đóng gói `v1.0`):**
   - Chạy 1 lượt `evals.run --all` với `openai/gpt-oss-20b` + `LLM_REASONING_EFFORT=low`, chạy live comparison UC-03/UC-06 và cập nhật `docs/reports/` (§4.2).
   - Hoàn thiện tài liệu, điền họ tên/MSSV, kiểm `gitleaks`, quay video demo và gắn tag `v1.0` (§5).

### Bộ lệnh kiểm tra bắt buộc trước khi merge / gắn tag `v1.0`

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe scripts/check_skills.py
.\.venv\Scripts\python.exe scripts/validate_kb.py
.\.venv\Scripts\python.exe -m evals.run --check
.\.venv\Scripts\python.exe -m evals.check_trace_samples
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/trace_view.py --verify-audit
.\.venv\Scripts\python.exe -m evals.attacks
```
