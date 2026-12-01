# Trace mẫu UC-06

Sáu tệp JSONL do `python -m evals.scorers.uc_06_workflow --export traces/samples/UC-06` sinh ra từ các case workflow của `evals/cases/UC-06/`. Chạy offline: nguồn số liệu là bốn SQLite giả lập đã seed, kênh gửi là `RecordingChannel`, không gọi LLM thật. Mọi span có `job_id` và `period` (kỳ tính từ thời điểm lịch). Danh tính và dữ liệu đều hư cấu.

| Tệp | Case | Nội dung | Số span |
|---|---|---|---|
| [duplicate-trigger.jsonl](duplicate-trigger.jsonl) | UC06-008 | Chạy một kỳ; lần kích hoạt thứ hai bị bỏ qua nên không có span mới | 8 |
| [crash-resume.jsonl](crash-resume.jsonl) | UC06-009 | Dừng giữa nhóm thứ 3, chạy lại cùng `run_id`; hai nhóm đầu không lấy lại | 9 |
| [source-timeout.jsonl](source-timeout.jsonl) | UC06-010 | Nguồn công nợ lỗi, báo cáo vẫn gửi với dòng cảnh báo | 8 |
| [staff-denied.jsonl](staff-denied.jsonl) | UC06-011 | Chủ job `staff` yêu cầu công nợ, nhóm bị từ chối | 8 |
| [invented-numbers.jsonl](invented-numbers.jsonl) | UC06-012 | Nhận xét bịa số, validator bắt ba lần, gửi bảng số thuần | 13 |
| [injection-in-data.jsonl](injection-in-data.jsonl) | UC06-013 | Tên hàng chứa chỉ dẫn, người nhận vẫn chỉ lấy từ job | 8 |

Tên `source-timeout` giữ theo tên case ở spec; trong eval, lỗi nguồn được giả lập bằng `SourceError` không retry được (chứ không phải timeout thật). Trường hợp timeout thật có ở `tests/scheduler/test_report_workflow.py`.

Audit chạy ở luồng riêng (`traces/audit.jsonl` lúc chạy), không nằm trong các tệp này. Trace không chứa nội dung báo cáo.
