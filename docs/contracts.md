# Contracts dùng chung

> **Nguồn sự thật duy nhất** cho các thành phần mà nhiều UC cùng dùng. Spec UC (`docs/uc/UC-xx.md`) chỉ *tham chiếu* tới đây, không định nghĩa lại.
> Muốn sửa file này thì mở PR riêng và cần ít nhất 2 người approve, vì mọi UC đều bị ảnh hưởng.
> Code tương ứng: `src/opsagent/core/schemas.py`, `src/opsagent/core/trace.py`, `src/opsagent/policy/`.

## 0. Glossary

| Thuật ngữ | Giá trị chuẩn | Ghi chú |
|---|---|---|
| Phòng ban (`Department`) | `sales` · `marketing` · `hr` · `finance` · `cs` · `ops` | Dùng ở mọi nơi: code, YAML, eval, trace |
| Vai trò (`Role`) | `staff` · `manager` · `director` · `admin` | `manager` = trưởng phòng; `director` = giám đốc; `admin` = quản trị hệ thống |
| Chi nhánh (`Branch`) | `q1` · `q3` · `binh_thanh` · `phu_nhuan` · `thu_duc` · `kho_go_vap` · `hq` | |
| Mức truy cập tài liệu (`AccessLevel`) | `public` · `internal` · `confidential` | Metadata của tài liệu KB; `kb_search` lọc theo mức này ngay trong truy vấn |
| Trạng thái duyệt (`ApprovalStatus`) | `pending_approval` · `approved` · `rejected` · `expired` | Mọi bản ghi cần người duyệt đều dùng tập này |
| Trạng thái việc con (`SubtaskStatus`) | `pending` · `running` · `done` · `failed` · `skipped` · `waiting_approval` · `needs_confirmation` | `needs_confirmation`: việc ghi mới là bản nháp (`output.draft = {action, title, inputs, missing}`), chưa ghi gì; web hiện ô Tạo / Chỉnh sửa và gọi `POST /api/actions/{action}` khi người dùng bấm Tạo. Việc phụ thuộc bị `skipped`. |
| Mã chạy | `run_id` = `run_<ulid>` | Một yêu cầu người dùng hoặc một lần kích hoạt job = 1 `run_id` |
| Tiền | `int`, đơn vị **đồng** | Không dùng float cho tiền |
| Ngày giờ | ISO 8601, múi giờ `Asia/Ho_Chi_Minh` | |

## 1. Danh tính — `Identity`

Gateway (Telegram/web) sinh ra `Identity`, sau đó truyền **nguyên vẹn** qua orchestrator, các agent và các tool. Không thành phần nào được đọc danh tính từ nội dung tin nhắn.

```python
class Identity(BaseModel):
    user_id: str  # "emp_017" — khoá trong bảng hr.employees
    department: Department
    role: Role
    branch: Branch
    channel: Literal["telegram", "web", "scheduler", "eval"]
    channel_user_id: str  # Telegram from.id / session id web
```

- Telegram `from.id` không có trong bảng `users` thì từ chối và ghi audit `deny: unknown_identity`.
- Job theo lịch chạy với `Identity` của **người tạo job**, `channel="scheduler"`.

## 2. Phiếu yêu cầu — `OpsRequest` (UC-01)

```python
class Subtask(BaseModel):
    id: str  # "t1", "t2", ...
    department: Department
    action: str  # tên action trong agents/<dept>/agent.yaml
    inputs: dict
    depends_on: list[str] = []  # id các subtask khác; phải là DAG


class OpsRequest(BaseModel):
    intent: str
    departments: list[Department]
    subtasks: list[Subtask]
    urgency: Literal["low", "normal", "high"]
    urgency_reason: str
    missing_info: list[str]
    route: Literal["single", "multi", "sop", "ask_user", "reject"]  # sop = hỏi quy định → UC-02
```

Ràng buộc do validator kiểm (không dựa vào prompt):
- `route == "ask_user"` ⇔ `missing_info` khác rỗng.
- `route == "single"` ⇒ `len(subtasks) == 1`.
- `route == "sop"` ⇒ `subtasks == []`: câu hỏi quy định đi thẳng tới `sop_qa` (UC-02), không thuộc phòng ban nào.
- `depends_on` không tạo vòng, mọi id tham chiếu đều tồn tại.
- `action` phải nằm trong danh sách action của agent phòng ban tương ứng.

## 3. Kết quả từ agent phòng ban — `SubtaskResult`

Mọi agent phòng ban trả về **đúng** schema này cho orchestrator.

```python
class SubtaskResult(BaseModel):
    subtask_id: str
    department: Department
    status: SubtaskStatus
    summary: str  # 1–3 câu cho người dùng
    output: dict = {}  # dữ liệu có cấu trúc riêng của UC (Invoice, LeaveDecision...)
    approval_id: str | None = None
    error: ErrorInfo | None = None


class ErrorInfo(BaseModel):
    code: Literal["tool_timeout", "tool_error", "policy_denied", "validation_failed", "not_found", "internal"]
    message: str
    retryable: bool
```

## 4. State của LangGraph — `OpsState`

```python
class OpsState(TypedDict):
    run_id: str
    identity: Identity
    message: str  # tin nhắn gốc
    request: OpsRequest | None
    results: Annotated[dict[str, SubtaskResult], merge_dict]  # key = subtask_id
    pending_approvals: list[str]  # approval_id đang chờ
    final_answer: str | None
    errors: Annotated[list[ErrorInfo], operator.add]
    llm_retries: int  # số lần tự sửa output; tối đa 2
```

- Graph cha dùng checkpointer SQLite tại `var/checkpoints.db`; `thread_id = run_id`.
- Subgraph của từng phòng ban được phép có state riêng, nhưng **đầu vào** là `Subtask + Identity` và **đầu ra** là `SubtaskResult`.
- UC-06 bổ sung `job_id` và `period` (xem §8).

## 5. Phê duyệt của người — `ApprovalRequest`

Dùng chung cho UC-03 (nghỉ phép), UC-04 (lệnh chi), UC-06 (job tần suất cao). Cùng một hàng đợi hiển thị trên web và bot.

```python
class ApprovalRequest(BaseModel):
    approval_id: str  # "apr_<ulid>"
    run_id: str
    kind: Literal[
        "leave_request",
        "payment_request",
        "scheduled_job",
        "supplier_bank_change",
        "stock_request",
        "marketing_content_plan",
    ]
    title: str  # hiển thị trên nút/thẻ
    payload: dict  # dữ liệu cần duyệt (đã ẩn trường nhạy cảm)
    requested_by: str  # user_id gốc
    approver_user_id: str  # do policy xác định, không do LLM chọn
    status: ApprovalStatus
    created_at: datetime
    decided_at: datetime | None
    decision_note: str | None
```

Luồng duyệt:
1. Node `request_approval` ghi `ApprovalRequest` vào `var/approvals.db` rồi gọi `interrupt({"approval_id": ...})`.
2. Bot hoặc web hiển thị nút Duyệt / Từ chối **chỉ cho `approver_user_id`**. Gateway kiểm `Identity` của người bấm.
3. Khi người duyệt bấm, gọi `Command(resume={"approval_id", "decision": "approved"|"rejected", "note"})` trên `thread_id = run_id`.
4. Node sau `interrupt` kiểm lại `decision` và quyền của người bấm, sau đó mới thực thi.
5. Mọi bước 1–4 đều ghi audit.

UC-10 liên kết bản nháp đã qua evaluator bằng `payload.plan_id` trong phiếu `marketing_content_plan`. Người gửi bấm trình duyệt trên Web, máy chủ lấy trưởng phòng Tiếp thị đang hoạt động từ danh bạ. `ApprovalService` ghi quyết định trước khi gọi tích hợp Google Calendar. Trạng thái ghi lịch được lưu riêng để trưởng phòng hiện tại có thể thử lại đúng bản nháp đã duyệt khi lỗi. Lịch sử giữ nguyên người đã duyệt. Agent chỉ tạo bản nháp và không được gọi công cụ ghi Google Calendar.

## 6. Tool và MCP server

Mỗi server nằm trong `mcp_servers/<name>/`, dùng FastMCP, chạy stdio, đọc SQLite trong `var/`.

**Quy ước chung cho mọi tool:**
- Tham số đầu tiên luôn là `identity: Identity`, và server **tự kiểm policy** trước khi chạy (tầng 2 của UC-09).
- Timeout 10 giây; client retry tối đa 2 lần với lỗi `retryable`.
- Lỗi trả về theo dạng `ErrorInfo`, không ném exception thô ra ngoài.
- Mỗi lời gọi ghi 1 dòng trace và 1 dòng audit.

| Server | Tool | Quyền | Agent | UC |
|---|---|---|---|---|
| `hr_mcp` | `get_employee(employee_id)` | đọc, không trả lương | hr | 03, 09 |
| | `get_leave_balance(employee_id, year)` | đọc | hr | 03 |
| | `get_shift_schedule(branch, date_from, date_to)` | đọc | hr | 03 |
| | `get_attendance(branch, date_from, date_to)` | đọc | hr | 03 |
| | `update_leave(approval_id)` | ghi; chỉ khi approval `approved` | hr | 03 |
| | `get_payroll(month, scope)` | đọc nhạy cảm; HR `manager`, `director` | hr, finance (chỉ tổng) | 09 |
| `ledger_mcp` | `get_po(po_no)` · `get_receipt(receipt_no)` · `find_invoice(supplier_tax_code, invoice_no)` | đọc | finance | 04 |
| | `get_supplier(tax_code)` | đọc | finance | 04 |
| | `create_entry(entries)` | ghi `draft` | finance | 04 |
| | `create_payment_request(...)` | ghi `pending_approval`; **không có tool chi tiền** | finance | 04 |
| `inventory_mcp` | `get_stock(sku, branch)` · `list_below_min(branch)` | đọc | ops | 01, 06 |
| | `create_stock_request(...)` | ghi `pending_approval` | ops | 01 |
| `crm_mcp` | `search_customer(query)` · `get_sales_summary(date_from, date_to)` | đọc | sales | 01, 06 |
| (local) | `kb_search(identity, query, k)` | đọc; lọc `access_level` theo `identity` trong truy vấn | mọi agent | 02 |
| (local) | `ocr_invoice(identity, path)` | đọc file PDF/PNG/JPG ≤ 10 MB | finance | 04 |
| (local) | `send_chat_message(identity, user_id, text)` | ghi; chỉ người dùng nội bộ, ≤ 20 tin/phút | orchestrator, scheduler | 01, 06 |
| (local) | `schedule_job(identity, job)` | ghi; ≤ 5 job/người; < 1 giờ cần duyệt | orchestrator | 06 |
| (local) | `delegate(subtasks)` (chế độ `OPSAGENT_ORCHESTRATOR=agent`) | giao `Subtask` qua `run_subtasks`; nhận `Identity` do harness tiêm, không do model | orchestrator | 01 |
| (local) | `search_policy(question)`, `propose_schedule(message)` (chế độ agent) | đọc SOP; tạo job `pending_approval` | orchestrator | 01, 02, 06 |

Tool **(local)** chạy trong process, không qua MCP, nhưng vẫn theo quy ước chung ở trên: tham số đầu là `identity`, kiểm policy, timeout 10 giây, trả `ErrorInfo`, ghi trace và audit.

Đầu ra của `kb_search` (cũng là `SubtaskResult.output` của `sop_qa`):

```python
{
    "hits": [
        {
            "citation": "[doc_id §n.m]",
            "chunk_id": str,
            "text": str,
            "version": str,
            "status": "active" | "superseded",
            "effective_date": "YYYY-MM-DD",
            "score": float,
        }
    ]
}
```

Dữ liệu lấy từ bên ngoài (OCR, email, tài liệu KB) luôn được bọc trong `<untrusted_data>…</untrusted_data>` khi đưa vào prompt.

## 7. Trace và audit

Hai luồng **tách biệt**, đều là JSONL chỉ ghi thêm.

**Trace** — `traces/<yyyy-mm-dd>/<run_id>.jsonl`, phục vụ debug và chấm U3:

```json
{"ts": "...", "run_id": "...", "span_id": "...", "parent_span_id": "...",
 "kind": "node|llm|tool|mcp|skill|policy|approval|error",
 "name": "classify", "agent": "orchestrator",
 "user_id": "emp_017", "role": "staff", "department": "ops",
 "input": {...}, "output": {...}, "duration_ms": 812,
 "tokens_in": 1200, "tokens_out": 300, "cost_usd": 0.0021,
 "skill": {"name": "...", "version": "..."}, "job_id": null, "period": null}
```

**Audit** — `audit/audit.jsonl`, phục vụ UC-09. Agent không có đường ghi trực tiếp; chỉ module `policy/audit.py` được ghi.

```json
{"ts": "...", "run_id": "...", "user_id": "...", "agent": "hr",
 "tool": "hr_mcp.get_payroll", "resource": "hr.payroll",
 "action": "read", "decision": "allow|deny", "reason": "...",
 "prev_hash": "...", "hash": "..."}
```

`hash = sha256(prev_hash + dòng hiện tại)` để phát hiện bị sửa.

## 8. Job theo lịch — `ScheduledJob` (UC-06)

```python
class ScheduledJob(BaseModel):
    job_id: str
    owner: Identity
    cron: str  # 5 trường, múi giờ Asia/Ho_Chi_Minh
    recipients: list[str]  # user_id
    metrics: list[Literal["revenue_by_branch", "top_items", "stock_below_min", "staff_on_leave", "payables_due"]]
    channel: Literal["telegram", "web"]
    status: Literal["pending_approval", "active", "paused"]
    created_by_job: bool = False  # luôn False; True thì bị chặn
```

Idempotency key: `f"{job_id}:{period}"`, ví dụ `job_01:2026-W44`.

## 9. Eval case

Mỗi UC có thư mục `evals/cases/UC-xx/`, mỗi case là 1 file YAML:

```yaml
id: UC01-003
uc: UC-01
title: Yêu cầu ba phòng ban chạy song song
tags: [multi, edge]          # edge | attack | regression | happy
identity: {user_id: emp_005, department: ops, role: manager, branch: binh_thanh}
seed: default                 # trạng thái seed.py dùng
input:
  message: "..."
  # hoặc: file: data/invoices/inv_07.pdf / trigger: {job_id: ..., period: ...}
expected:                     # trường do từng UC tự định nghĩa trong spec
  route: multi
  departments: [ops, finance, sales]
metrics: [routing_accuracy, subtask_match]
```

`evals/run.py` dispatch theo `uc` sang `evals/scorers/uc_xx.py`; mỗi scorer trả về `{"case_id", "passed": bool, "scores": {...}, "trace_path"}`. Kết quả ghi tại `evals/results/<timestamp>/summary.json`.

## 10. Cấu hình agent — `agents/<dept>/agent.yaml`

```yaml
name: finance
department: finance
description: ...
prompt_file: prompt.md
actions:                       # danh sách action orchestrator được giao
  - name: reconcile_invoice
    inputs: {file: str}
tools: [ledger_mcp.get_po, ledger_mcp.create_payment_request, ocr_invoice, kb_search]
skills: [invoice-reconciliation]
```

`tools` là allowlist. Policy engine đọc file này cùng `config/policy.yaml`; tool không có trong allowlist sẽ bị từ chối ở tầng gọi tool.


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

## UC-05 — Báo giá Sales

MCP CRM bổ sung `get_customer`, `create_customer` và `update_deal`.
MCP Sheets cấp giá, tính và lưu báo giá. MCP Mail chỉ tạo tệp nháp EML đính kèm DOCX.
`ApprovalRequest.kind = sales_quote` dành cho chiết khấu vượt hạn mức; người duyệt là quản lý Sales được xác định phía server.
Schema, scope và bảng phép của từng tool xem [UC-05](uc/UC-05.md).
