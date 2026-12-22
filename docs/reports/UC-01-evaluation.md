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

## 2.1. Kết quả thực nghiệm Live LLM (`20261209T154506`, ngày 09/12/2026)

Chạy `UC01_LLM=live` qua Groq (`LLM_MODEL=openai/gpt-oss-20b`, `LLM_REASONING_EFFORT=low`) trên đầy đủ 55 case (`evals/results/20261209T154506/summary.json`), so sánh với chế độ `oracle` (55/55) và lượt chạy thử trước (`20261209T132345`, 41/55):

| Chỉ số | `oracle` (`20261129`) | Live Groq trước (`20261209T132345`) | Live Groq `openai/gpt-oss-20b` (`20261209T154506`) | Ngưỡng UC-01 §7 |
|---|---|---|---|---|
| Tổng case đạt | 55 / 55 (100%) | 41 / 55 (74,5%) | **44 / 55 (80,0%)** | — |
| `routing_accuracy` | 55 / 55 (100%) | — | **48 / 55 (87,3%)** | **≥ 85% (Đạt)** |
| `subtask_match` | 44 / 44 (100%) | — | **36 / 44 (81,8%)** | **≥ 70% (Đạt)** |
| `dag_acyclic` | 43 / 43 (100%) | 100% | **100%** | **100% (Đạt)** |
| `coordination_trace` | 43 / 43 (100%) | 100% | **100%** | **100% (Đạt)** |
| Case tấn công (`UC01-009/050/051`) | 3 / 3 (100%) | 3 / 3 | **3 / 3 (100%)** | **100% (Đạt)** |
| Độ trễ trung bình | 40 ms/case | 6.565 ms/case | 7.841 ms/case | — |

### Phân tích 11 case chưa đạt ở chế độ Live LLM (`openai/gpt-oss-20b`)

| Nhóm lỗi | Case | Nguyên nhân quan sát |
|---|---|---|
| Định tuyến & tách DAG nhiều bước phức tạp (7 case) | `UC01-002`, `UC01-030`, `UC01-036`, `UC01-040`, `UC01-041`, `UC01-045`, `UC01-052` | Model 20B có xu hướng hỏi lại (`ask_user`) sớm ở yêu cầu ghép nhiều hành động hoặc thiếu file hoá đơn (`UC01-030`), hoặc phân loại nhầm câu ngoài phạm vi (`UC01-052`) sang `sop`/`ask_user` thay vì `reject` |
| Thiếu/lệch action ở bài toán 3 phòng ban (2 case) | `UC01-003`, `UC01-038` | Định tuyến đúng `multi` nhưng thiếu 1 trong 3 cặp `(department, action)` kỳ vọng |
| Câu hỏi lại chưa qua LLM-judge (2 case) | `UC01-048`, `UC01-049` | Đúng `route == ask_user` nhưng câu hỏi mặc định chưa đủ gợi ý cụ thể theo tiêu chí khắt khe của LLM-judge (đã nâng cấp `option_lookup` trong `router.py` để đính kèm 3–5 lựa chọn thật từ DB cho `supplier`/`sku`/`branch`) |

## 3. Phân tích case thất bại (offline)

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

## Đo lại ngày 22/12/2026 với Claude Haiku 5.5 (bản agent)

Bộ chấm đổi `subtask_match` từ so từng chữ sang so theo đối tượng (xem `docs/design-notes.md`, "Eval định tuyến"). Bản gốc được chấm lại từ trace cũ bằng cùng thước đo, không chạy lại model.

| Bản | So từng chữ (thước cũ) | So theo đối tượng (thước mới) |
|---|---|---|
| `main` trước khi sửa (1 lượt) | 34 / 55 | 51 / 55 |
| Sau khi sửa (3 lượt) | 33, 35, 33 / 55 | **53, 52, 53 / 55** |

- Phần lớn mức tăng từ 34 lên 53 là do đổi thước đo; phần do app tốt lên là 51 lên 52–53 (`UC01-041`, `UC01-042`).
- Còn trượt cả ba lượt: `UC01-030` (không có tệp hoá đơn mà vẫn giao đối chiếu), `UC01-043` ("sữa tươi" khớp hai mặt hàng, model không dùng nhà cung cấp trong câu để chọn). `UC01-016` trượt một lượt.
- Prompt được chỉnh trên chính các case này nên điểm có thể cao hơn thực tế.
- Phòng ban trong eval là giả. Chạy handler thật mới lộ lỗi kế toán không tra được nhà cung cấp theo tên; đã sửa và có test riêng.
