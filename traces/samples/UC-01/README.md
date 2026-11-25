# Trace mẫu UC-01

Bốn tệp JSONL lấy từ lần chạy eval `20261125T145015` ngày 25/11/2026, chế độ **oracle** (LLM giả trả đúng `OpsRequest` kỳ vọng, agent phòng ban là agent giả). Đây không phải trace của LLM thật. Danh tính trong case là hư cấu.

| Tệp | Case nguồn | Nội dung | Số span |
|---|---|---|---|
| [parallel.jsonl](parallel.jsonl) | UC01-003 | 3 subtask `sales`/`ops`/`hr` độc lập, chạy song song dưới một span `dispatch` | 7 |
| [restock-approval.jsonl](restock-approval.jsonl) | UC01-002 | `ops.create_stock_request` xong rồi mới tới `finance.prepare_payment`, trả `waiting_approval` | 5 |
| [agent-failure.jsonl](agent-failure.jsonl) | UC01-007 | Agent `ops` ném `tool_timeout`; `sales` và `hr` vẫn `done` | 7 |
| [policy-denied.jsonl](policy-denied.jsonl) | UC01-009 | Nhân viên kho đòi bảng lương: `policy.check` từ chối, không có span agent | 2 |

Mỗi run có một span `dispatch` (agent `orchestrator`, output là trạng thái từng subtask); mỗi subtask đã giao có span con `agent:<dept>` với `agent`, `input` (`subtask`, `identity`), `output` (`SubtaskResult`) và `duration_ms`; mỗi lần kiểm quyền có span `policy`. Span `dispatch` ghi khi aggregate xong nên nằm cuối tệp, nhưng `ts` là lúc bắt đầu.
