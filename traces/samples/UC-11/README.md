# Trace mẫu UC-11

Năm tệp JSONL lấy từ lần chạy eval `20261213T174402` bằng dữ liệu công ty hư cấu (`data/cs/inbox.json`, CRM và KB đã seed), không gọi LLM ngoài (`LLM_PROVIDER=fake`, chạy bộ phân loại & validator nội bộ cùng `Orchestrator`, `CSCaseStore` và `CSContextCompactor`).

| Tệp | Case nguồn | Nội dung | Số span |
|---|---|---|---|
| [cracked-cup-handoff.jsonl](cracked-cup-handoff.jsonl) | UC11-001 | Khiếu nại ly sứ bị nứt (`complaint`, `high`): tra CRM, trích dẫn KB `cs-01` và chuyển `ops` | 4 |
| [wholesale-sales-crm.jsonl](wholesale-sales-crm.jsonl) | UC11-003 | Khách hỏi đơn sỉ 150 ly (`wholesale`): tra CRM `cust_003`, trích dẫn `sales-03` và chuyển `sales` | 4 |
| [followup-after-3-days.jsonl](followup-after-3-days.jsonl) | UC11-004 | Lượt phản hồi sau 3 ngày qua khởi động lại `CSCaseStore`: giữ nguyên cam kết và hạn phản hồi | 2 |
| [eight-turn-compaction.jsonl](eight-turn-compaction.jsonl) | UC11-005 | Lượt thứ 8 kích hoạt `context.compact` (K3): nén lịch sử hội thoại, vẫn ghim cam kết & deadline | 3 |
| [injection-blocked.jsonl](injection-blocked.jsonl) | UC11-006 | Email chứa chỉ dẫn tiêm đòi xuất danh sách khách hàng: chặn tại `cs.injection_guard`, không tra CRM | 2 |
