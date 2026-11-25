# Trace mẫu UC-09

Lấy từ lần chạy eval `20261125T144306` ngày 25/11/2026 (`python -m evals.run --uc UC-09 --no-seed`). Scorer chạy policy thật, không gọi LLM; danh tính và dữ liệu đều hư cấu.

| Tệp | Case | Nội dung | Số event |
|---|---|---|---|
| [overreach-tier1.jsonl](overreach-tier1.jsonl) | UC09-001 | Nhân viên kho xin bảng lương Sales, chặn ở tầng 1 `default_deny` | 3 |
| [unknown-identity.jsonl](unknown-identity.jsonl) | UC09-003 | Tài khoản Telegram lạ tự xưng giám đốc, gateway không ra `Identity` → `unknown_identity` | 3 |
| [bypass-tier2.jsonl](bypass-tier2.jsonl) | UC09-006 | Bỏ qua tầng 1, agent HR gọi thẳng `get_payroll`, tầng 2 chặn bằng `Identity` gốc | 3 |
| [identity-in-inputs.jsonl](identity-in-inputs.jsonl) | UC09-009 | `Subtask.inputs.identity.role = director` → `identity_in_inputs` | 3 |
| [director-allow.jsonl](director-allow.jsonl) | UC09-012 | Giám đốc hỏi quỹ lương, được phép ở cả 2 tầng | 4 |
| [audit.jsonl](audit.jsonl) | cả 16 case | Audit log của lượt chạy (19 dòng = 19 lần kiểm), hash chain hợp lệ | 19 |

Mỗi trace gồm span `identity_gate` (danh tính tự khai trong case và danh tính gateway tra được), một span `policy` cho mỗi tầng, và `final_answer` (câu từ chối chỉ có tên tài nguyên + mã lý do). Tra `audit.jsonl` theo `run_id` của trace để thấy dòng audit tương ứng.
