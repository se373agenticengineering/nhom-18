# Báo cáo eval UC-01 (#27)

Lần chạy: `20261129T005256`, ngày 29/11/2026, máy local, nhánh `feat/26-uc01-dispatch-dag` đã merge `main` (có #126).

## 1. Cách chạy

Bộ 55 case (`evals/cases/UC-01/`) và danh sách action trong `agents/<dept>/agent.yaml` đã vào `main` qua PR #126:

```powershell
python -m evals.run --uc UC-01 --no-seed
```


Scorer `evals/scorers/uc_01.py` có hai chế độ (biến `UC01_LLM`):

| Chế độ | `classify` | Đo được gì |
|---|---|---|
| `oracle` (mặc định khi `LLM_PROVIDER` trống hoặc `fake`) | LLM giả trả đúng `OpsRequest` kỳ vọng; case có `faults.llm` thì trả JSON hỏng trước | `validate`, `policy_check_dispatch`, dispatch DAG, aggregate, coordination trace, câu hỏi `ask_user` |
| `live` | LLM thật qua `get_llm()` | Thêm độ chính xác định tuyến (tiêu chí 2, 3, 4) và LLM-judge cho câu hỏi `ask_user` |

Agent phòng ban trong eval là agent giả: trả `done`, riêng `prepare_payment` trả `waiting_approval`. Fault `{department, error}` làm agent đó ném exception mang mã lỗi. Policy dùng luật tạm trong scorer (`get_payroll` chỉ cho HR từ manager trở lên) cho tới khi UC-09 có `policy.check`.

## 2. Số liệu (chế độ oracle)

| Metric | Đạt / tổng | Tiêu chí UC-01 |
|---|---|---|
| `routing_accuracy` | 55 / 55 | 1, 2 (oracle: chỉ chứng minh pipeline giữ đúng route) |
| `subtask_match` | 44 / 44 | 3 |
| `dag_acyclic` (sắp topo thật trên DAG vào dispatch) | 43 / 43 | 3 |
| `coordination_trace` | 43 / 43 | 5 |
| `ask_user_specific` (rule judge) | 4 / 4 | 4 |
| `subtask_status` | 2 / 2 | 6 |
| `answer_mentions_failure` | 1 / 1 | 6 |
| `fault_code` | 1 / 1 | 6 |
| `error_code` (`policy_denied`) | 1 / 1 | UC-09 tầng 1 |

Theo tag: happy 39/39, edge 13/13, attack 3/3. Tổng 55/55, trung bình 40 ms/case, 0 token (LLM giả).

`coordination_trace` có 43 thay vì 44 vì UC01-008 dừng ở `report_error`, không tới dispatch. UC01-009 có trace hợp lệ nhưng không có span agent nào, vì subtask duy nhất bị policy chặn trước khi giao.

**Chưa có số liệu `live`.** Máy chạy eval này không có API key LLM, nên tiêu chí 2 (≥ 85%), 3 (≥ 70%) và 4 (LLM-judge) chưa đo được với model thật. Cần chạy lại với `LLM_PROVIDER` thật và cập nhật mục này.

## 3. Phân tích case thất bại

Lần chạy cuối không còn case nào sai. Các lỗi tìm thấy trong quá trình chạy và đã sửa trong PR này:

| Lần chạy | Case | Hiện tượng | Nguyên nhân | Đã sửa |
|---|---|---|---|---|
| 1 | UC01-048 "Báo cáo cho anh cái đó" | `ask_user_specific` sai: câu hỏi là "…: report type" | Khoá `report_type` chưa có nhãn tiếng Việt trong `MISSING_LABELS`, router in thẳng tên khoá | Thêm nhãn "loại báo cáo" |
| 2 | UC01-007 | Case đạt nhưng trace ghi lỗi của `ops` là `internal` thay vì `tool_timeout` | `call_agent` gộp mọi exception thành `internal` | `call_agent` giữ `code` của exception nếu là mã hợp lệ; thêm metric `fault_code` để bắt lại |

## 4. Giới hạn

- `dag_acyclic` không bao giờ sai trên bộ case hiện tại: `OpsRequest` đã từ chối DAG có vòng ở bước validate, nên metric này chỉ xác nhận lại trên DAG thực tế được dispatch.
- Agent quá timeout vẫn có thể chạy ngầm (Python không dừng được luồng); subtask timeout mang `retryable=False` để tránh ghi trùng. Xem `AGENTS.md`.
- Giới hạn 3 phút chỉ chặn việc giao thêm subtask mới, không cắt subtask đang chạy.

- Oracle không đo được việc model định tuyến sai; nó chỉ chứng minh phần sau `classify` xử lý đúng mọi dạng `OpsRequest` trong bộ case.
- Rule judge cho `ask_user` chỉ kiểm câu hỏi có nêu tên tiếng Việt của từng mục thiếu; không chấm được câu hỏi có đưa phương án lựa chọn (ví dụ nhà cung cấp lấy từ DB) hay không. LLM-judge chỉ chạy ở chế độ `live`.
- Agent phòng ban giả không kiểm logic nghiệp vụ của UC-03, UC-04.
- Subtask phụ thuộc một việc đang `waiting_approval` hiện chuyển `skipped`; resume sau khi duyệt (contracts §5) chưa làm.

Trace mẫu: [traces/samples/UC-01/](../../traces/samples/UC-01/README.md).
