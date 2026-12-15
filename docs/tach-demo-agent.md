# Tách `demo_agent.py`: hướng dẫn chuyển handler phòng ban

`src/opsagent/api/demo_agent.py` gom phần điều phối và handler của nhiều phòng ban vào một file, nên các PR dễ xung đột.
Handler từng phòng chuyển sang `src/opsagent/assistant/departments/<dept>.py`. Phòng Kho (`ops.py`) đã chuyển và là bản mẫu.

## Đã chuyển

| File | Nội dung | Tên cũ trong `demo_agent.py` |
|---|---|---|
| `assistant/sop.py` | Nhánh SOP, dự phòng BM25 | `_default_sop_handler`, `_ACTIVE_CONVERSATION_CONTEXT` |
| `assistant/small_talk.py` | Chào hỏi, từ chối, chặn chuyển tiền | `_detect_social_intent`, `_reply_social`, `_default_reject_handler` |
| `assistant/schedule_intent.py` | Nhận diện yêu cầu lập lịch | `_is_schedule_request` |
| `assistant/options.py` | Gợi ý cho `ask_user` | `_default_option_lookup` |
| `assistant/departments/ops.py` | Handler Kho | `_default_ops_handler`, `_resolve_inventory_sku` |
| `assistant/departments/common.py` | `handler_run_id`, `tool_failure` | `_handler_run_id` |

`demo_agent.py` vẫn import các tên cũ ở bảng trên dưới dạng alias, nên code và test đang dùng chúng không phải sửa.

## Còn lại

| Phần | Người làm | Khi nào |
|---|---|---|
| `_default_sales_handler` | phuocthuan123vt | Sau khi #220 merge |
| `_default_finance_handler`, `_resolve_invoice_file`, `finance_resume` | huynhhoangtuvan-ops | Lúc nào cũng được |
| `_default_cs_handler` | truongto1110 | Lúc nào cũng được |
| `_default_hr_handler` và các hàm ca làm, bảng lương, danh bạ | truongto1110 | Sau khi #234 merge |
| Bản nháp (`_confirm_writes`), `DemoOpsAgent` | CallMeeTiiu | Sau khi #234 merge |

## Cách làm cho một phòng ban

1. Tạo `assistant/departments/<dept>.py`, chuyển nguyên văn handler và hàm phụ chỉ phòng đó dùng.
2. Viết class `<Dept>Handler` như `OpsHandler`: `handle` chỉ rẽ theo `subtask.action`, mỗi action một method.
   Hàm `make_<dept>_handler(...)` trả về `.handle`.
3. Lỗi từ tool dùng `tool_failure(subtask, department, res["error"], "<câu dự phòng>")`.
4. Trong `demo_agent.py`, xoá bản cũ và import tên mới dưới alias cũ.
5. Không sửa test cũ trong PR này. Test cũ phải qua nguyên vẹn thì mới chắc hành vi không đổi.
6. Chạy đủ lệnh ở `AGENTS.md` mục 4.

## Giữ nguyên khi chuyển

- Chữ trong câu trả lời, mã lỗi, `output`, `approval_id`.
- `Identity` gốc truyền thẳng vào tool; không tự dựng danh tính hay bỏ qua kiểm quyền.
- Thứ tự rẽ nhánh. Ví dụ `get_stock` không có mã hàng vẫn rơi về `list_below_min`.
- Module trong `departments/` không import `demo_agent.py`, tránh import vòng.

## Lưu ý cho PR đang mở

- **#220:** dòng `"sales_quote": "Chiết khấu báo giá"` phải thêm vào `_APPROVAL_KIND_LABELS` trong
  `assistant/departments/ops.py` thay vì `demo_agent.py`.
- **#234:** phần sửa handler HR, bản nháp và `DemoOpsAgent` vẫn áp vào `demo_agent.py`; chỉ khối import cần ghép tay.
