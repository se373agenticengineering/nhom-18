# Kết quả eval UC-05

Lệnh `python -m evals.run --uc UC-05 --no-seed` chạy mỗi ca trên một SQLite mới do scorer seed, dùng MCP in-process thật và dữ liệu hư cấu. Lần kiểm `20261214T121355` đạt 10/10, không có ca lỗi.

| Chỉ số | Mẫu số | Kết quả |
| --- | --- | --- |
| Báo giá đúng đơn giá, chiết khấu và tổng | Ba ca có SKU hợp lệ và giá kỳ vọng (004, 007, 008) | 3/3 (100%) |
| Tạo khách trùng | Hai lần yêu cầu tạo với hồ sơ gần trùng (003, 009) | 0/2 (0%) |
| Hồ sơ mới hợp lệ | Ca 001 và 010 | Mỗi ca tăng đúng 1 khách, kể cả ca xác nhận khách khác có tên gần giống |
| Chiết khấu trên hạn mức | Ca 004 và 008 | Chờ duyệt, chỉ tạo DOCX và email nháp sau duyệt |
| SKU không tồn tại và CRM tạm ngừng | Ca 005 và 006 | Lỗi có mã riêng, không suy ra giá hoặc tạo hồ sơ |

Scorer dùng đầu vào có cấu trúc để kiểm giá và thao tác ghi. Bộ ca này không đo độ chính xác của LLM khi phân loại câu chat. Trace thực thi mẫu ở `traces/samples/UC-05/quote-after-approval.jsonl`.
