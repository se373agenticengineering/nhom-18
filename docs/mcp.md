# Giao diện các MCP Server (`opsagent.mcp`)

Hệ thống Business Ops Agent (Cà phê Gỗ Mộc) tách biệt dữ liệu từng phòng ban thành 4 MCP server độc lập theo `contracts.md §6`: `hr_mcp`, `ledger_mcp`, `inventory_mcp`, và `crm_mcp`.

## 1. Quy ước chung

- **Transport**: Hỗ trợ `inproc` (trong process, chạy qua giao thức MCP chuẩn) và `stdio` (`python -m opsagent.mcp.<server> --data-dir <dir>`).
- **Tham số hệ thống**: Mọi tool đều nhận `identity: dict` (theo `Identity` tại `contracts.md §1`) và `run_id: str` ở đầu chữ ký hàm do harness gắn; LLM không tự điền hai trường này.
- **Định dạng lỗi**: Mọi lỗi nghiệp vụ, phân quyền hoặc kỹ thuật đều trả về `{"error": ErrorInfo}` (`code`, `message`, `retryable`), không ném traceback ra client (`safe_tool`).
- **Timeout & Retry**:
  - Timeout phía server: `10 giây` / lần gọi (`tool_timeout`, `retryable=True`).
  - Tool đọc được retry tối đa `2` lần khi gặp `retryable=True`.
  - Tool ghi (`no_retry`) không bao giờ retry tự động để tránh tạo side-effect trùng lặp.
- **Audit & Trace**: Mọi lần gọi tool đều ghi trace `mcp` ở client và audit `allow` / `deny` ở server (`opsagent.policy.audit`).

---

## 2. `hr_mcp` — Dữ liệu Nhân sự (UC-03)

- **Module**: `opsagent.mcp.hr_mcp` · **Client**: `HRMCPClient`
- **Resource (SQLite `hr.db`)**: `employees`, `leave_balance`, `leave_requests`, `shifts`, `attendance`, `payroll` (không trả lương qua tool HR chuẩn).
- **Quyền & Scope**:
  - Nhân viên `staff`: chỉ đọc hồ sơ, số dư phép, ca làm việc, chấm công của chính mình.
  - `manager` chi nhánh: đọc nhân sự/ca/chấm công trong `identity.branch`.
  - `hr`, `director`, `admin`: đọc phạm vi toàn công ty; `update_leave` chỉ thực thi khi `approval.status == 'approved'`.

| Tool | Loại | Tham số nghiệp vụ | Đầu ra chính |
|---|---|---|---|
| `get_employee` | Đọc | `employee_id: str` | Thông tin nhân viên (ẩn lương) |
| `get_leave_balance` | Đọc | `employee_id: str, year: int` | `annual_days`, `used_days`, `remaining_days` |
| `get_shift_schedule` | Đọc | `branch: str, date_from: str, date_to: str, employee_id?: str` | Danh sách ca làm việc |
| `get_attendance` | Đọc | `branch: str, date_from: str, date_to: str, employee_id?: str` | Dữ liệu chấm công thực tế |
| `update_leave` | Ghi | `approval_id: str` | Cập nhật nghỉ phép sau khi đã duyệt |

---

## 3. `ledger_mcp` — Sổ cái & Mua hàng (UC-04)

- **Module**: `opsagent.mcp.ledger_mcp` · **Client**: `LedgerMCPClient`
- **Resource (SQLite `ledger.db`, `approvals.db`)**: `purchase_orders`, `receipts`, `invoices`, `suppliers`, `entries`, `payment_requests`, `employees`, `approvals`.
- **Quyền & Scope**:
  - Chỉ `department == "finance"` hoặc `role in ("director", "admin")` được phép gọi (`policy_denied` cho phòng ban khác).
  - **Không có tool chi tiền trực tiếp.**
  - `create_entry` chỉ chấp nhận `status="draft"` (từ chối `posted`).
  - `create_payment_request` luôn tạo bản ghi `status="pending_approval"`; người duyệt được gắn cứng theo hạn mức (`<= 20.000.000đ`: Kế toán trưởng `emp_004`; `> 20.000.000đ`: Giám đốc `emp_001`).

| Tool | Loại | Tham số nghiệp vụ | Đầu ra chính |
|---|---|---|---|
| `get_po` | Đọc | `po_no: str` | Chi tiết đơn đặt hàng và `items` |
| `get_receipt` | Đọc | `receipt_no?: str, po_no?: str` | Chi tiết phiếu nhập kho và `items` thực nhập |
| `find_invoice` | Đọc | `supplier_tax_code: str, invoice_no: str` | `{"found": bool, "invoice": dict \| null}` |
| `get_supplier` | Đọc | `tax_code: str` | Hồ sơ NCC và `bank_account` đã đăng ký |
| `create_entry` | Ghi (`draft`) | `entries: list[dict]` | Danh sách bút toán `status="draft"` |
| `create_payment_request` | Ghi (`pending_approval`) | `supplier_tax_code: str, amount: int, reason: str, po_no?: str` | `request_id`, `approval_id`, `approver_user_id`, `status="pending_approval"` |

---

## 4. `inventory_mcp` — Tồn kho & Nhập hàng (UC-01, UC-06)

- **Module**: `opsagent.mcp.inventory_mcp` · **Client**: `InventoryMCPClient`
- **Resource (SQLite `inventory.db`, `approvals.db`)**: `items`, `stocks`, `stock_requests`, `branches`, `approvals`.
- **Quyền & Scope**:
  - Chỉ `department == "ops"` hoặc `role in ("director", "admin")` được phép gọi.
  - **Branch scope**: Nhân viên/quản lý `ops` tại chi nhánh bán lẻ (`q1`, `q3`, `binh_thanh`, `phu_nhuan`, `thu_duc`) chỉ đọc tồn kho và tạo yêu cầu nhập hàng cho đúng `identity.branch`; truy vấn chi nhánh khác trả `policy_denied`. Tài khoản `hq`, `kho_go_vap`, `director`, `admin` thao tác được mọi chi nhánh.
  - `create_stock_request` luôn tạo bản ghi ở trạng thái `pending_approval`.

| Tool | Loại | Tham số nghiệp vụ | Đầu ra chính |
|---|---|---|---|
| `get_stock` | Đọc | `sku: str, branch?: str` | Thông tin mặt hàng, `stocks` theo chi nhánh, `total_quantity` |
| `list_below_min` | Đọc | `branch?: str` | Danh sách mặt hàng `quantity <= min_stock_level` |
| `create_stock_request` | Ghi (`pending_approval`) | `sku: str, branch: str, quantity: int` | `request_id`, `approval_id`, `status="pending_approval"` |

---

## 5. `crm_mcp` — Khách hàng & Doanh thu (UC-01, UC-06)

- **Module**: `opsagent.mcp.crm_mcp` · **Client**: `CrmMCPClient`
- **Resource (SQLite `crm.db`)**: `customers`, `orders`.
- **Quyền & Scope**:
  - Chỉ `department == "sales"` hoặc `role in ("director", "admin")` được phép gọi.
  - Toàn bộ tool đều chỉ đọc (read-only).
  - **Branch scope**: Nhân sự `sales` cấp chi nhánh chỉ đọc thống kê đơn hàng thuộc `identity.branch`; `hq`, `kho_go_vap`, `director`, `admin` xem được toàn hệ thống.

| Tool | Loại | Tham số nghiệp vụ | Đầu ra chính |
|---|---|---|---|
| `search_customer` | Đọc | `query: str` | `customers: list[dict]`, `count: int` |
| `get_sales_summary` | Đọc | `date_from: str, date_to: str, branch?: str` | `order_count`, `total_revenue`, `by_branch` |
