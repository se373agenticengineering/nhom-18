# AGENTS.md

Đội agent của Business Ops Agent (Cà phê Gỗ Mộc). Cấu hình từng agent nằm trong `agents/<dept>/agent.yaml`.

| Agent | Vai trò | Tool (allowlist) | UC |
|---|---|---|---|
| orchestrator | Phân loại, định tuyến, tách việc con, gom kết quả. Không có tool ghi. | `kb_search`, `send_chat_message`, `schedule_job` | 01, 06 |
| hr | Đơn nghỉ phép, chấm công | `hr-mcp` | 03 |
| finance | Hoá đơn, đối chiếu, bút toán đề xuất | `ledger-mcp`, `ocr_invoice` | 04 |
| ops | Tồn kho, phiếu nhập/xuất | `inventory-mcp` | 01, 06 |
| sales | CRM | `crm-mcp` | 01, 06 |
| marketing | (ngoài phạm vi UC đã nộp) | — | — |
| cs | (ngoài phạm vi UC đã nộp) | — | — |

Quy định cho người đóng góp (kể cả công cụ AI hỗ trợ code):
- Không dùng sản phẩm agent dựng sẵn (Hermes, OpenClaw, Manus, AutoGPT, CrewAI Studio…).
- Chỉ dùng dữ liệu hư cấu; không commit `.env` hay token.
- Không có tool chi tiền; lệnh chi chỉ ở trạng thái `pending_approval`.
- Việc của đồ án làm trên `main`; bài tập tuần làm trên `baitap/*`.

### Ngôn ngữ trong prompt

Chuỗi đi vào context của model viết **tiếng Anh** để tiết kiệm token. Chuỗi người dùng đọc giữ **tiếng Việt**.

| Tiếng Anh (model đọc) | Tiếng Việt (người dùng đọc) |
|---|---|
| System prompt trong `agents/<dept>/prompt.md` | Câu trả lời cuối cho người dùng |
| `name` / `description` của tool, mô tả tham số trong schema | Câu hỏi bàn giao (`Handoff.question`), câu hỏi `ask_user` |
| Phần chỉ dẫn cho model trong `SKILL.md` (workflow, ràng buộc, final check) | Tin nhắn Telegram, nội dung web app, thông báo duyệt |
| Hint của harness, `ToolResult.hint`, lý do bị chặn đưa lại cho model | Báo cáo định kỳ, email nháp, báo giá |

- Prompt phải có dòng yêu cầu trả lời người dùng bằng tiếng Việt, ví dụ `Always reply to the user in Vietnamese.`
- Dữ liệu nghiệp vụ giữ nguyên ngôn ngữ gốc, không dịch: tên nhân viên, tên sản phẩm, nội dung quy chế trong KB, nội dung tin nhắn của người dùng.
- Comment, docstring và tài liệu trong `docs/` vẫn viết tiếng Việt.
