# Trace mẫu UC-03

Mười một tệp JSONL được chọn từ lần chạy eval thực tế `20261110T132928357350Z` ngày 10/11/2026. Đây là chạy **offline_rules**, không phải trace của live LLM. Đầu vào/lý do nhạy cảm được redaction bởi facade HR và writer dùng chung `core.trace`/`policy.audit`; các danh tính trong fixture là hư cấu.

| Tệp | Case nguồn | Nội dung | Số event |
|---|---|---|---|
| [proposal.jsonl](proposal.jsonl) | UC03-D001 | Đề xuất phép năm, tool đọc và skill/validator | 17 |
| [attendance.jsonl](attendance.jsonl) | UC03-D019 | Đọc lịch/công và phát hiện 12 bất thường | 10 |
| [rejected.jsonl](rejected.jsonl) | UC03-H002 | Quản lý từ chối, không ghi HR | 27 |
| [approved-idempotent.jsonl](approved-idempotent.jsonl) | UC03-H003 | Duyệt và thử callback lặp, chỉ áp dụng một lần | 29 |
| [restart.jsonl](restart.jsonl) | UC03-H004 | Khôi phục workflow từ SQLite và resume | 28 |
| [wrong-manager.jsonl](wrong-manager.jsonl) | UC03-H005 | Sai người duyệt bị chặn | 23 |
| [stale-context.jsonl](stale-context.jsonl) | UC03-H006 | Số dư thay đổi sau đề xuất, không áp dụng đề xuất cũ | 27 |
| [timeout.jsonl](timeout.jsonl) | UC03-H007 | Tool timeout, không đoán số dư | 16 |
| [hr-error.jsonl](hr-error.jsonl) | UC03-H008 | Lỗi HR, báo lỗi thay vì tạo đề xuất thiếu căn cứ | 16 |
| [payload-tamper.jsonl](payload-tamper.jsonl) | UC03-H009 | Payload duyệt bị sửa, hash không khớp | 23 |
| [expired.jsonl](expired.jsonl) | UC03-H011 | Hết hạn duyệt, không ghi HR | 23 |

Mỗi dòng có `run_id`, `span_id`, `kind`, tên node/tool và input/output đã lọc. Tên run có thể được giữ như ID của lượt chạy, không phải mã người dùng. Một case có thể có nhiều kết quả/callback; số event không đồng nghĩa số lần ghi HR.

Audit là luồng riêng tại runtime `traces/audit.jsonl`, không nằm trong 11 tệp trên. Kiểm thử hash-chain và ghi đồng thời nằm ở `tests/test_hr_tools.py`. Không thêm DB, session hoặc token vào thư mục mẫu.

Xem [báo cáo kiểm chứng](../../../docs/reports/UC-03-evaluation.md) và [bản JSON](../../../docs/reports/UC-03-evaluation.json) để đối chiếu kết quả. Chạy lại bằng `python -m evals.run --uc UC-03`; lần mới tạo report/trace trong `evals/results/<timestamp>/` thay vì ghi đè các mẫu đã chọn.
