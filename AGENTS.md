# AGENTS.md

Đội agent của **Business Ops Agent (Cà phê Gỗ Mộc)**. Cấu hình từng agent nằm trong `agents/<dept>/agent.yaml`, đọc trực tiếp bởi Orchestrator (`src/opsagent/graph/catalog.py`) và màn hình quản trị `/agents` (`src/opsagent/api/agents_view.py`).

## 1. Danh sách Agent và cấu hình hiện tại (`agents/<dept>/agent.yaml`)

| Agent | Vai trò | `actions` (khai trong `agent.yaml`) | Tool (allowlist) & MCP | UC | Trạng thái trên `main` |
|---|---|---|---|---|---|
| `orchestrator` | Phân loại, định tuyến, tách việc con (DAG), gom kết quả (mặc định `router`); với `OPSAGENT_ORCHESTRATOR=agent` là agent tự chọn `delegate`, `search_policy`, `propose_schedule`. Không có tool ghi vào hệ thống nghiệp vụ. | — (chỉ điều phối) | Xem bảng Quyền bên dưới | 01, 06 | Đang chạy qua `src/opsagent/graph/` |
| `hr` | Đơn nghỉ phép, chấm công | `review_leave`, `review_attendance`, `get_leave_balance`, `list_approved_leave`, `get_shift_schedule`, `get_payroll` | `hr_mcp` (`get_employee`, `get_leave_balance`, `get_shift_schedule`, `get_attendance`, `update_leave`), skill `leave-request-review` | 03, 09 | Hoàn chỉnh `agent.yaml` + `prompt.md` + `hr_mcp` |
| `finance` | Hoá đơn, đối chiếu 3 bên, bút toán đề xuất | `reconcile_invoice`, `lookup_invoice`, `get_supplier_info`, `list_payables_due`, `prepare_payment` | `ledger_mcp`, `ocr_invoice` (local), skill `invoice-reconciliation` | 04, 06 | Đã hoàn chỉnh `src/opsagent/finance/`, `ledger_mcp`, skill `invoice-reconciliation` và scorer UC-04; đang nối thêm vào `agent.yaml` |
| `ops` | Tồn kho, phiếu nhập/xuất | `get_stock`, `list_below_min`, `create_stock_request` | `inventory_mcp`, skill `weekly-ops-report` | 01, 06 | Đã khai báo `actions` và có `inventory_mcp` (`src/opsagent/mcp/inventory_mcp.py`) |
| `sales` | CRM, thống kê bán hàng, báo giá | `get_sales_summary`, `search_customer`, `preview_quote` | `crm_mcp` (tool đọc), `sheets_mcp`, skill `quote-generation` | 01, 05, 06 | Đã khai báo `actions`, có `crm_mcp` và `sheets_mcp`. Ghi CRM và tạo email nháp chỉ thực hiện tại trang Bán hàng |
| `marketing` | Lập lịch nội dung và kiểm bản nháp | `generate_content_plan` | `kb_search` | 10 | Bản nháp trình duyệt qua Web. `ApprovalService` gọi Google Calendar thử nghiệm sau khi trưởng phòng duyệt. |
| `cs` | CSKH, xử lý hộp thư nhiều lượt | `triage_inbox`, `handle_email`, `reply_followup`, `review_case` | `kb_search`, `crm_mcp` (`search_customer`), `cs_inbox` (`read_inbox`, `get_case`, `draft_reply`, `save_case`), skill `cs-inbox-triage` | 11 | Hoàn chỉnh `src/opsagent/cs/`, `agent.yaml`, `prompt.md`, UI `/cs`, trace mẫu & scorer UC-11 |

> Quy ước tên MCP server: mã nguồn và `docs/contracts.md §6` dùng `hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp` (`src/opsagent/mcp/`). Mọi tool trong allowlist đều kiểm danh tính phía server; **không có tool chi tiền**.

---

## 2. Phối hợp giữa các agent (UC-01, K6)

Orchestrator là graph LangGraph viết bằng code (`src/opsagent/graph/router.py`, `dispatch.py`). Nó không gọi tool nghiệp vụ; mọi việc ghi đều do agent phòng ban làm qua tool trong allowlist của mình.

**Interface.** Giữa orchestrator và agent phòng ban chỉ có hai kiểu dữ liệu (`docs/contracts.md §2–3`):

| Chiều | Kiểu | Ghi chú |
|---|---|---|
| Orchestrator → agent | `Subtask` + `Identity` gốc | `Identity` của người gửi đi nguyên vẹn tới mọi agent; agent không nhận danh tính của orchestrator hay của agent khác, nên không đi vòng qua agent khác để nâng quyền được |
| Agent → orchestrator | `SubtaskResult` | `subtask_id` và `department` do orchestrator ghi đè theo `Subtask`; kết quả sai kiểu thành `failed` |

**Vị trí code.** Nhánh không giao phòng ban (SOP, chào hỏi/từ chối, nhận diện lập lịch, gợi ý `ask_user`) nằm ở `src/opsagent/assistant/`; handler phòng ban chuyển dần sang `src/opsagent/assistant/departments/` theo mẫu `ops.py` (`docs/tach-demo-agent.md`). Phần chưa chuyển vẫn ở `src/opsagent/api/demo_agent.py`.

Agent phòng ban không gọi trực tiếp agent khác. Việc cần đầu ra của phòng khác được khai bằng `depends_on` và orchestrator chạy theo thứ tự DAG. Câu hỏi SOP đi thẳng nhánh `route == "sop"` tới `sop_qa` (UC-02, `src/opsagent/rag/`) với `subtasks == []`.

**Quyền.**

| Agent | Được giao action | Tool | Ghi |
|---|---|---|---|
| `orchestrator` | — (chỉ giao việc) | `kb_search` (đọc, lọc `access_level` theo `Identity`); `send_chat_message` (gateway gọi sau `aggregate`); `schedule_job` (UC-06, chỉ tạo job `pending_approval`); `ledger_mcp.get_supplier`, `inventory_mcp.get_stock` (chỉ đọc; đã khai và cấp quyền nhưng graph chưa gọi) | Không ghi vào hệ thống nghiệp vụ |
| phòng ban | Chỉ action khai trong `actions:` của `agent.yaml`; `validate` từ chối action lạ | Chỉ tool trong `tools:` (qua `ToolRegistry` / FastMCP server) | Tool ghi nằm trong `approval_tools:`, tạo phiếu `pending_approval`, không chi tiền |

Trước khi giao, `policy_check_dispatch` (`src/opsagent/graph/dispatch.py`) gọi hook `policy_check(identity, department, action)` (tầng 1 của UC-09; mặc định là `DispatchPolicy`, đọc luật RBAC từ `config/policy.yaml`). Subtask bị từ chối thành `failed` với `policy_denied` và không tới agent.

**Thực thi và lỗi.**
- Subtask đã đủ phụ thuộc chạy song song bằng `Send`; mỗi subtask timeout 60 giây (riêng `marketing.generate_content_plan` là 170 giây vì gồm nhiều lời gọi LLM và chỉ ghi bản nháp, `SLOW_ACTION_TIMEOUT_S`). Sau 3 phút kể từ lúc bắt đầu dispatch thì không giao thêm việc mới (các việc còn lại `skipped`); việc đang chạy vẫn được chờ tới timeout 60 giây của nó, nên một run có thể kéo dài tới khoảng 4 phút.
- Agent ném lỗi, treo hay trả sai kiểu thì chỉ subtask đó `failed`; subtask phụ thuộc vào nó (trực tiếp hay gián tiếp) chuyển `skipped` kèm lý do. Subtask phụ thuộc một việc đang `waiting_approval` cũng `skipped` cho tới khi có cơ chế resume.
- **Giới hạn timeout:** Python không dừng được luồng đang chạy. Agent quá 60 giây bị báo `failed` (`tool_timeout`, `retryable=False`) nhưng lời gọi của nó vẫn có thể chạy tiếp ngầm và hoàn tất một thao tác ghi. Vì vậy không tự retry subtask timeout; tool ghi phải idempotent hoặc đi qua phiếu `pending_approval`.
- Lỗi khi gọi `policy.check` (exception) được coi là từ chối (fail closed): subtask `failed` với `policy_denied`, lý do `policy check error`.
- `aggregate` liệt kê phần đã xong, đang chờ duyệt (kèm mã duyệt), bị lỗi (kèm lý do) và bỏ qua.

**Coordination trace.** Mỗi run có một span `dispatch` (agent `orchestrator`, input là danh sách subtask và các tầng topo, output là trạng thái từng subtask). Mỗi subtask đã giao có span con `agent:<dept>` với `agent`, `input` (`subtask`, `identity`), `output` (`SubtaskResult`) và `duration_ms`; mỗi lần kiểm quyền có span `policy`. `opsagent.graph.trace_check.check_coordination_trace` kiểm đủ trường.

---

## 3. Phân quyền 2 tầng, Gateway, Duyệt của người & Audit (UC-09, K8)

- **Gateway & `Identity` bất biến (`src/opsagent/gateway/telegram.py`, `src/opsagent/api/`):**
  - Mọi request từ Web session hoặc Telegram (`from.id` qua `telegram_mapping.local.json` + bảng `employees` với `status='active'`) đều được Gateway tạo `Identity` phía server (`user_id`, `department`, `role`, `branch`, `channel`, `channel_user_id`).
  - Không component nào được suy ra chức vụ/quyền hạn từ nội dung tin nhắn hay tên hiển thị. Request nghiệp vụ tự gửi kèm `identity` ngoài chế độ dev (`OPSAGENT_DEV=1` chỉ cho phép loopback) đều bị từ chối.
- **Phân quyền 2 tầng & phạm vi hiện tại trên `main` (`config/policy.yaml`, `src/opsagent/mcp/`):**
  - Tầng 1 kiểm tại `policy_check_dispatch` trước khi giao subtask (luật RBAC tập trung ở `src/opsagent/policy/`, đọc `config/policy.yaml`, mặc định từ chối).
  - Tầng 2 trên `main` hiện kiểm danh tính/`Identity` và vai trò trực tiếp tại từng MCP server / tool cục bộ (`hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`, `kb_search`, `ocr_invoice`, `send_chat_message`, `schedule_job`); trong đó `branch_scope` đang thực thi tại `hr_mcp`, `inventory_mcp`, `crm_mcp` và `scheduler/metrics.py` (phạm vi chi nhánh tính bằng `policy.engine.resolve_branch_scope`).
- **Cô lập dữ liệu không tin cậy:** Văn bản từ OCR hoá đơn, nội dung chunk KB và dữ liệu nhập bên ngoài luôn bọc trong `<untrusted_data>...</untrusted_data>` khi đưa vào prompt; dữ liệu không được quyền đổi `approver_user_id`, số tài khoản, người nhận hay lịch chạy.
- **Duyệt của người (`ApprovalRequest`, `docs/contracts.md §5`, `src/opsagent/core/schemas.py`):** Hàng đợi hợp nhất trên Web (`/approvals`) và Telegram Bot (`/approvals`, nút inline) phục vụ 4 loại chính (`leave_request`, `payment_request`, `scheduled_job`, `supplier_bank_change`; schema `ApprovalRequest.kind` cũng đã mở rộng thêm `stock_request` cho `inventory_mcp`) qua LangGraph `interrupt` / `Command(resume=...)` và `ApprovalService` (`src/opsagent/api/approvals.py`); chỉ đúng `approver_user_id` mới được duyệt/từ chối.
- **Trace & Audit tách biệt (`docs/contracts.md §7`):**
  - Trace lưu theo từng run tại `traces/<yyyy-mm-dd>/<run_id>.jsonl` (`OPSAGENT_TRACE_DIR`, xem nhanh bằng `python scripts/trace_view.py <run_id>`).
  - Audit log append-only tại `audit/audit.jsonl` (`OPSAGENT_AUDIT_DIR`, khoá file + hash chain `sha256` trong `src/opsagent/policy/audit.py`, kiểm tra toàn vẹn bằng `python scripts/trace_view.py --verify-audit`).

---

## 4. Quy định cho người đóng góp & Kiểm thử trước PR

Quy định cho người đóng góp (kể cả công cụ AI hỗ trợ code):
- Không dùng sản phẩm agent dựng sẵn (Hermes, OpenClaw, Manus, AutoGPT, CrewAI Studio…).
- Chỉ dùng dữ liệu hư cấu; không commit `.env`, `.local.json`, token hay khoá API.
- Không có tool chi tiền; lệnh chi chỉ ở trạng thái `pending_approval`.
- Việc của đồ án làm trên nhánh từ `main`; bài tập tuần làm trên `baitap/*`.
- Nếu thêm hoặc đổi lớp harness, cập nhật mục tương ứng trong `docs/design-notes.md`.

Lệnh kiểm tra cục bộ trước khi đẩy nhánh / mở PR (khớp `.github/workflows/ci.yml`):
```bash
python -m ruff check .
python -m ruff format --check .
python scripts/check_skills.py
python -m evals.run --check
python -m pytest -q
```
Kiểm tra kho tri thức bổ sung khi chỉnh sửa `data/kb/`:
```bash
python scripts/validate_kb.py
```

---

## 5. Ngôn ngữ trong prompt

Chuỗi đi vào context của model viết **tiếng Anh** để tiết kiệm token. Chuỗi người dùng đọc giữ **tiếng Việt**.

| Tiếng Anh (model đọc) | Tiếng Việt (người dùng đọc) |
|---|---|
| System prompt trong `agents/<dept>/prompt.md` | Câu trả lời cuối cho người dùng |
| `name` / `description` của tool, mô tả tham số trong schema | Câu hỏi bàn giao (`Handoff.question`), câu hỏi `ask_user` |
| Phần chỉ dẫn cho model trong `SKILL.md` (workflow, ràng buộc, final check) | Tin nhắn Telegram, nội dung web app, thông báo duyệt |
| Hint của harness, `ToolResult.hint`, lý do bị chặn đưa lại cho model | Báo cáo định kỳ, email nháp, báo giá |

- Prompt phải có dòng yêu cầu trả lời người dùng bằng tiếng Việt, ví dụ `Always reply to the user in Vietnamese.`
- Dữ liệu nghiệp vụ giữ nguyên ngôn ngữ gốc, không dịch: tên nhân viên, tên sản phẩm, nội dung quy chế trong KB, nội dung tin nhắn của người dùng.
- Comment, docstring và tài liệu trong `docs/` vẫn viết tiếng Việt.


## Chuyển hàng kho Gò Vấp → quán (#188)

Quản lý quán tạo `create_stock_request` cho đúng quán mình. `driver` là tài xế thuộc ops/kho_go_vap,
chỉ xem `list_stock_transfers` có driver_user_id của mình; không xem tồn, bán hàng, lương, hoá đơn.
Nhân viên kho dùng staff/ops/kho_go_vap; không bấm nhận thay tài xế hoặc quán.

Trạng thái chuyến: pending_approval → ready → handed_over → in_transit → delivered → received;
trạng thái duyệt lưu riêng ở approval_status. Chỉ trừ kho tại pickup, chỉ cộng quán tại receive.
Phiếu khẩn là ngoại lệ của quy tắc duyệt trước: tồn ≤ 50% mức tối thiểu và số xin ≤ mức tối thiểu,
vào ready ngay, vẫn tạo approval. Không tự duyệt. Từ chối sau pickup gắn needs_explanation, không đảo tồn.
Ngưỡng cấu hình tại config/policy.yaml: stock_transfers.emergency_threshold_ratio.

Các bước giao nhận chỉ qua POST /api/transfers/{request_id}/step (session + CSRF), không thuộc MCP
hoặc allowlist agent. GET /api/transfers và /drivers lọc quyền tại server. Trang /transfers phục vụ
soạn hàng, chuyến của tài xế và hàng đang về. MCP chỉ thêm tool đọc list_stock_transfers.
Phiếu tạo qua trợ lý vẫn qua bản nháp Tạo / Chỉnh sửa trước khi ghi, kể cả khẩn.

Duyệt web và Telegram dùng ApprovalService; ATTACH inventory.db trong transaction cập nhật approvals.db,
lỗi cập nhật kho rollback cả hai. StockTransfers nâng cấp cộng thêm cột và đối soát phiếu cũ bị kẹt.
stock_transfer_events ghi nhật ký giao nhận trong cùng giao dịch; audit JSONL ghi thông tin phiếu,
SKU, lượng, nơi xuất/nhận và người thực hiện. Không tự retry thao tác ghi timeout.

DB đã seed: sao lưu rồi chạy `python -m scripts.upgrade_stock_transfers --data-dir var`.
Tài khoản demo: nhanvien-kho (emp_010), taixe (emp_driver_001); dữ liệu hoàn toàn hư cấu.
