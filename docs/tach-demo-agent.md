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
| `assistant/departments/common.py` | `handler_run_id`, `tool_failure`; vòng lặp tool dùng chung (`run_dept_loop`, `Recorder`, `ToolSpec`, `DeadlineLLM`) | `_handler_run_id` |
| `assistant/departments/ops_agent.py` | Agent Kho tự chọn tool đọc (chỉ chế độ `agent`) | mới (#238 E2) |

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

## Chuyển sang agent tự chọn tool

Dành cho phòng ban muốn dùng `OPSAGENT_ORCHESTRATOR=agent`: model tự chọn tool đọc, còn việc ghi và duyệt vẫn do code quyết. Mẫu là `assistant/departments/ops_agent.py`; phần dùng chung ở `departments/common.py`. Với `router` (mặc định) không có gì đổi: handler cố định cũ vẫn chạy.

1. **Giữ handler cố định.** `OpsHandler` vẫn là đường dự phòng và là nơi xử lý action ghi. Agent mới bọc nó, không thay nó.
2. **Chia action.** Action đọc đi vào vòng lặp (`LOOP_ACTIONS`). Action ghi (tạo phiếu, đề nghị chi, đổi dữ liệu) và danh sách duyệt cho handler cố định: tool ghi không có trong schema của model, nên model có "nghe lời" dữ liệu cũng không gọi được.
3. **Viết `build_tools(rec, ...)`.** Mỗi tool là một hàm `func(identity, ...)` có kiểu (đừng đặt `from __future__ import annotations` trong module này vì registry đọc kiểu từ chữ ký), dùng `rec.run("tên_ngắn", args, lambda: client.call(...))`. `rec` ghi dữ liệu gốc cho `output` và trả cho model bản đã bọc `<untrusted_data>` ở các trường tên, ghi chú. Tên đăng ký (`ToolSpec.name`) phải đúng tên trong `tools:` của `agents/<dept>/agent.yaml`, ví dụ `inventory_mcp.get_stock`.
4. **Gọi `run_dept_loop(dept, llm, tools, rec, task, identity, run_id=...)`.** Hàm dựng `ToolRegistry` có kiểm quyền tầng 2 trên danh tính gốc (model không thấy và không điền được `identity`), nạp prompt bằng `load_prompt(dept)`, chạy `AgentLoop` với ngân sách 6 bước, 45 giây, 100.000 token, `effort=medium`. Mỗi lượt LLM bị giới hạn theo thời gian còn lại của ngân sách (`DeadlineLLM`), nên LLM chậm cũng trả về trước giới hạn 60 giây của một việc con.
5. **Trả `SubtaskResult` như cũ.** `summary` là câu của model (số liệu phải có trong kết quả tool, harness kiểm). `output` giữ đúng hình dạng mà web đang vẽ (`shape_output`), tool phụ nằm ở khoá `additional`. `ok` chỉ khi vòng lặp kết thúc `DONE`, có câu trả lời và đã chạy ít nhất một tool; ngược lại (LLM lỗi, hết ngân sách, trả lời mà chưa tra gì) gọi lại handler cố định.
6. **Sửa `agents/<dept>/prompt.md`** (tiếng Anh, có dòng "Always reply to the user in Vietnamese"): liệt kê đúng các tool đọc, nói rõ tên hàng và ghi chú là dữ liệu, và nếu tool báo không có quyền chi nhánh thì nói với người dùng chứ không tìm đường vòng.
7. **Nối vào `DemoOpsAgent`.** Ở chỗ dựng `dept_agents`, chọn `make_<dept>_agent_handler(...)` khi `self._orchestrator_mode == "agent"` và handler cố định khi `router`. Câu gốc của người dùng đến agent qua `common.ACTIVE_USER_MESSAGE` (orchestrator đặt trước khi giao việc), vì `Subtask` chỉ có `action` và `inputs`.
8. **Test tối thiểu** (xem `tests/assistant/test_ops_agent.py`): một câu cần hai tool và số liệu đúng; số bịa bị sửa một lần rồi dùng handler cố định; nhân viên không đọc được chi nhánh khác dù hỏi trong chat; tên hàng chứa câu lệnh không được làm theo (tool ghi vắng trong schema, không có phiếu mới); LLM lỗi, hết ngân sách và LLM chậm đều rơi về handler cố định; action ghi không đi qua model.

Chưa có: span trace riêng cho từng bước của vòng lặp phòng ban (handler chỉ nhận `Subtask` và `Identity`, không nhận tracer); mỗi lần gọi tool vẫn có dòng audit từ hook tầng 2 và từ MCP server.

