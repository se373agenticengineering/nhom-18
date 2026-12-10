# Trace mẫu theo UC

Mỗi UC nộp có ít nhất một trace thành công trong thư mục riêng. Mỗi dòng JSONL là một span theo contracts §7. Dữ liệu đều hư cấu.

| UC | Thư mục | Trace thành công | Ghi chú |
|---|---|---|---|
| UC-01 | [UC-01/](UC-01/) | `parallel`, `restock-approval`, `agent-failure`, `policy-denied` | Chỉ mục trong [UC-01/README.md](UC-01/README.md) |
| UC-02 | [UC-02/](UC-02/) | 6 câu hỏi (`uc02-002`, `005`, `009`, `015`, `022`, `026`) | Chạy với LLM thật; có vòng sửa trích dẫn, bản hết hiệu lực, từ chối do quyền và do ngoài kho. Chỉ mục trong [UC-02/README.md](UC-02/README.md) |
| UC-03 | [UC-03/](UC-03/) | `approved-idempotent`, `attendance`, `proposal`, `rejected`, `restart`, `stale-context` | Năm trace còn lại (`expired`, `hr-error`, `payload-tamper`, `timeout`, `wrong-manager`) ghi lại ca lỗi nên không tính là thành công. Chỉ mục trong [UC-03/README.md](UC-03/README.md) |
| UC-04 | [UC-04/](UC-04/) | 5 trace (`UC04-001`, `006`, `010`, `012`, `015`) | Xuất từ scorer UC-04. Chỉ mục trong [UC-04/README.md](UC-04/README.md) |
| UC-06 | [UC-06/](UC-06/) | 6 trace workflow | Có `job_id` và `period`. Chỉ mục trong [UC-06/README.md](UC-06/README.md) |
| UC-09 | [UC-09/](UC-09/) | 5 trace (`overreach-tier1`, `unknown-identity`, `bypass-tier2`, `identity-in-inputs`, `director-allow`) | `audit.jsonl` là audit log, không phải trace nên checker bỏ qua. Chỉ mục trong [UC-09/README.md](UC-09/README.md) |

Kiểm tự động, chạy từ thư mục gốc repo:

```
python -m evals.check_trace_samples               # kiểm các UC đã có thư mục
python -m evals.check_trace_samples --require-all # trước khi nộp: thiếu UC nào cũng thoát mã 1
```

Một trace được tính là thành công khi mọi dòng đủ `ts`, `run_id`, `span_id`, `kind`, `name`, cả tệp chung một `run_id` và không có span `error`.
