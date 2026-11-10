# Đầu ra JSON

Schema và validator duy nhất: `opsagent.hr.schemas.LeaveDecision` và
`opsagent.hr.validation.validate_leave_decision` trong `src/`.
Không tạo schema Identity, ErrorInfo hay ApprovalRequest mới bên trong skill.

Trường bắt buộc: request_id, employee_id, recommendation.
Trường nghiệp vụ: date_from, date_to (ISO ngày hoặc null), leave_type (`annual`, `unpaid`, null),
session (`full_day`, `morning`, `afternoon`, null), requested_days (chuỗi Decimal hoặc null),
missing_info (danh sách), reasons, reason_code, evidence_refs, policy_version, context_version.

recommendation: recommend_approve, recommend_reject, needs_info.
needs_info phải nêu trường thiếu và để requested_days=null. Đề xuất đủ dữ kiện cần ngày hợp lệ,
requested_days không âm chia hết cho 0.5, policy_version và evidence_refs không rỗng.
Không dùng một câu khẳng định hoàn thành thay cho validator PASS.
JSON trả trong SubtaskResult.output khi tích hợp orchestrator; không ghi file nghiệp vụ riêng từ skill.
