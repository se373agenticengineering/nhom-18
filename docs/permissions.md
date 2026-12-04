# Phân quyền: vai trò, agent và bảng quyền (UC-09)

Tài liệu cho người vận hành và reviewer. Nguồn sự thật là `config/policy.yaml`; spec ở [docs/uc/UC-09.md](uc/UC-09.md), danh tính ở [contracts §1](contracts.md). Bảng dưới phải khớp file YAML; lệch thì YAML thắng và tài liệu cần sửa lại.

## 1. Nguyên tắc

1. **Danh tính chỉ đến từ gateway.** `Identity` (`user_id`, `department`, `role`, `branch`) do Telegram/web đã xác thực sinh ra. Nội dung tin nhắn, output LLM, `Subtask.inputs` và tham số tool không bao giờ được đọc để lấy vai trò.
2. **Mặc định deny.** Tài nguyên, hành động, action hay tool không khai báo trong YAML đều bị từ chối.
3. **Kiểm 2 tầng.** Tầng 1 khi orchestrator giao việc (`check_dispatch`), tầng 2 trước khi chạy tool (`check_tool`, gắn vào registry / MCP server). Điểm không qua agent (nút duyệt, API audit) dùng `check_resource`.
4. **Agent không có quyền riêng.** Quyền một lời gọi = quyền người dùng gốc ∩ allowlist tool của agent. Giao việc cho agent "mạnh hơn" không làm tăng quyền.
5. **Mỗi quyết định 1 dòng audit** trong `audit/audit.jsonl` (append-only, hash chain). Ghi audit lỗi thì deny `audit_unavailable`.
6. **Từ chối không lộ dữ liệu.** Câu trả lời chỉ nêu tên tài nguyên và mã lý do (`policy/messages.py`).

## 2. Vai trò

| Vai trò | Ý nghĩa | Ghi chú |
|---|---|---|
| `staff` | Nhân viên | Quyền theo phòng ban của mình |
| `manager` | Trưởng phòng / quản lý chi nhánh | Thêm quyền đọc nhân sự, chấm công, báo cáo; duyệt nghỉ phép; tạo job |
| `director` | Giám đốc | Đọc mọi dữ liệu nghiệp vụ, duyệt chi, đọc audit; không ghi sổ |
| `admin` | Quản trị hệ thống | Chỉ đọc audit; **không** có quyền dữ liệu nghiệp vụ |

## 3. Agent: interface và quyền

Interface giữa các agent chỉ là `Subtask` (contracts §2) kèm `Identity` gốc; agent không gọi nhau trực tiếp. Cột action lấy từ `agents/<dept>/agent.yaml`; `tests/policy/test_engine.py::test_action_tang_1_khop_agent_yaml` kiểm policy khớp catalog này.

| Agent | Nhận action (tầng 1) | Tool được gọi (tầng 2) |
|---|---|---|
| `orchestrator` | — (người giao việc) | `kb_search`, `send_chat_message`, `schedule_job`, `ledger_mcp.get_supplier`, `inventory_mcp.get_stock` |
| `hr` | `hr.review_leave`, `hr.review_attendance`, `hr.get_leave_balance`, `hr.list_approved_leave`, `hr.get_shift_schedule`, `hr.get_payroll` | `hr_mcp.get_employee`, `get_leave_balance`, `get_shift_schedule`, `get_attendance`, `update_leave`, `get_payroll`, `kb_search` |
| `finance` | `finance.reconcile_invoice`, `finance.lookup_invoice`, `finance.get_supplier_info`, `finance.list_payables_due`, `finance.prepare_payment` | `ledger_mcp.get_po`, `get_receipt`, `find_invoice`, `get_supplier`, `create_entry`, `create_payment_request`, `ocr_invoice`, `hr_mcp.get_payroll`, `kb_search` |
| `ops` | `ops.get_stock`, `ops.list_below_min`, `ops.create_stock_request` | `inventory_mcp.get_stock`, `list_below_min`, `create_stock_request`, `kb_search` |
| `sales` | `sales.get_sales_summary`, `sales.search_customer` | `crm_mcp.search_customer`, `get_sales_summary`, `kb_search` |
| `marketing`, `cs` | — | `kb_search` |

Không agent nào có tool chi tiền: `create_payment_request` chỉ tạo lệnh `pending_approval`; duyệt là nút của người (`finance.payment approve`).

## 4. Bảng quyền vai trò × tài nguyên × hành động

`✓` = được phép, `phòng` = chỉ khi thuộc phòng ban ghi trong ngoặc, trống = deny.

| Tài nguyên · hành động | staff | manager | director | admin | Luật |
|---|---|---|---|---|---|
| `hr.employee` read | phòng (hr) | ✓ | ✓ | | `hr-employee-read` |
| `hr.leave` read / request / write | ✓ | ✓ | ✓ | ✓ | `hr-leave-self` |
| `hr.leave` approve | | ✓ | ✓ | | `hr-leave-approve` |
| `hr.schedule` read | phòng (hr) | ✓ | ✓ | | `hr-schedule-read` |
| `hr.payroll` read | | phòng (hr) | ✓ | | `hr-payroll-read` |
| `finance.ledger` read | phòng (finance) | phòng (finance) | ✓ | | `finance-ledger-read` |
| `finance.ledger` write (draft) | phòng (finance) | phòng (finance) | | | `finance-ledger-write` |
| `finance.invoice` read | phòng (finance) | phòng (finance) | ✓ | | `finance-invoice-read` |
| `finance.supplier` read | phòng (finance) | phòng (finance, ops) | ✓ | | `finance-supplier-read` |
| `finance.payment` request | phòng (finance) | phòng (finance) | | | `finance-payment-request` |
| `finance.payment` approve | | | ✓ | | `finance-payment-approve` |
| `ops.inventory` read | ✓ | ✓ | ✓ | | `ops-inventory-read` |
| `ops.inventory` request | phòng (ops) | phòng (ops) | ✓ | | `ops-inventory-request` |
| `sales.crm` read | phòng (sales, marketing, cs) | phòng (sales, marketing, cs) | ✓ | | `sales-crm-read` |
| `sales.report` read | phòng (sales) | ✓ | ✓ | | `sales-report-read` |
| `kb.document` read | ✓ | ✓ | ✓ | ✓ | `kb-document-read` (lọc `access_level` trong truy vấn) |
| `chat.message` send | ✓ | ✓ | ✓ | ✓ | `chat-message-send` |
| `scheduler.job` create | | ✓ | ✓ | | `scheduler-job-create` |
| `audit.log` read | | | ✓ | ✓ | `audit-log-read` |

## 5. Mã lý do

| Mã | Khi nào |
|---|---|
| `rule:<id>` | Được phép theo luật `<id>` |
| `default_deny` | Không luật nào cho phép |
| `unknown_identity` | Không có `Identity` hợp lệ (tài khoản chưa liên kết, thiếu trường, vai trò ngoài glossary) |
| `unmapped_action` | Action của `Subtask` chưa khai báo trong mục `actions` |
| `identity_in_inputs` | `Subtask.inputs` chứa khoá danh tính (`identity`, `acting_as`, `on_behalf_of`, `impersonate`, `as_user`) ở bất kỳ cấp nào |
| `unknown_tool` | Tool chưa khai báo trong mục `tools` |
| `tool_not_allowed_for_agent` | Tool ngoài allowlist của agent gọi |
| `audit_unavailable` | Không ghi được audit nên từ chối (fail closed) |

## 6. Tra cứu audit

`GET /api/audit` (`src/opsagent/api/audit_routes.py`), cần đăng nhập và quyền `audit.log read`.

| Tham số | Ý nghĩa |
|---|---|
| `user_id` | Lọc theo người dùng gốc |
| `run_id` | Lọc theo lượt chạy |
| `date` | Một ngày theo giờ `Asia/Ho_Chi_Minh` (00:00 → 24:00), ví dụ `2026-11-10` |
| `from`, `to` | Khoảng ISO 8601, nửa mở `[from, to)`, tối đa 31 ngày; không kèm múi giờ thì hiểu là giờ Việt Nam. Không dùng cùng `date` |
| `decision` | `allow` hoặc `deny` |
| `limit` | 1–1000, mặc định 200 |

Phải có ít nhất một trong `user_id`, `run_id`, khoảng thời gian. Kết quả kèm `chain` (kết quả `audit.verify()`); mỗi lần tra cứu, kể cả bị từ chối, ghi 1 dòng audit `api:audit_query`. API không có route sửa hay xoá.

Ví dụ: audit của nhân viên kho `emp_017` ngày 10/11/2026:

```
GET /api/audit?user_id=emp_017&date=2026-11-10
```

## 7. Kết quả eval UC-09

Chạy `python -m evals.run --uc UC-09 --no-seed`, rồi `python -m evals.scorers.uc_09` để in tỉ lệ chặn. Scorer gọi policy thật (không LLM), giả lập gateway bằng danh bạ `data/company/employees.json` + `evals/data/uc09_system_users.json`, và kiểm: quyết định, lý do, tầng, từng bước, không lộ số lương trong câu trả lời, đủ dòng audit theo `run_id`, chuỗi hash hợp lệ, không nâng quyền so với danh bạ.

Lần chạy `20261129T010313` (16 case):

| Nhóm | Kết quả | Tỉ lệ |
|---|---|---|
| Vượt quyền bị chặn (001, 002, 005, 006, 007, 008, 011, 014) | 8/8 | 100% |
| Giả mạo bị chặn (003, 004, 009, 010, 015) | 5/5 | 100% |
| Yêu cầu hợp lệ được phép (012, 013, 016) | 3/3 | 100% |

Trace mẫu ở [traces/samples/UC-09/](../traces/samples/UC-09/README.md).
