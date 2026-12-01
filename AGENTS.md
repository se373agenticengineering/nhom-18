# AGENTS.md

Đội agent của Business Ops Agent (Cà phê Gỗ Mộc). Cấu hình từng agent nằm trong `agents/<dept>/agent.yaml`.

| Agent | Vai trò | Tool (allowlist) | UC |
|---|---|---|---|
| orchestrator | Phân loại, định tuyến, tách việc con, gom kết quả. Không có tool ghi vào hệ thống nghiệp vụ. | xem bảng Quyền bên dưới | 01, 06 |
| hr | Đơn nghỉ phép, chấm công | `hr-mcp` | 03 |
| finance | Hoá đơn, đối chiếu, bút toán đề xuất | `ledger-mcp`, `ocr_invoice` | 04 |
| ops | Tồn kho, phiếu nhập/xuất | `inventory-mcp` | 01, 06 |
| sales | CRM | `crm-mcp` | 01, 06 |
| marketing | (ngoài phạm vi UC đã nộp) | — | — |
| cs | (ngoài phạm vi UC đã nộp) | — | — |

## Phối hợp giữa các agent (UC-01, K6)

Orchestrator là graph LangGraph viết bằng code (`src/opsagent/graph/router.py`, `dispatch.py`). Nó không gọi tool nghiệp vụ; mọi việc ghi đều do agent phòng ban làm qua tool trong allowlist của mình.

**Interface.** Giữa orchestrator và agent phòng ban chỉ có hai kiểu dữ liệu (contracts §2–3):

| Chiều | Kiểu | Ghi chú |
|---|---|---|
| Orchestrator → agent | `Subtask` + `Identity` gốc | `Identity` của người gửi đi nguyên vẹn tới mọi agent; agent không nhận danh tính của orchestrator hay của agent khác, nên không đi vòng qua agent khác để nâng quyền được |
| Agent → orchestrator | `SubtaskResult` | `subtask_id` và `department` do orchestrator ghi đè theo `Subtask`; kết quả sai kiểu thành `failed` |

Agent phòng ban không gọi trực tiếp agent khác. Việc cần đầu ra của phòng khác được khai bằng `depends_on` và orchestrator chạy theo thứ tự DAG.

**Quyền.**

| Agent | Được giao action | Tool | Ghi |
|---|---|---|---|
| orchestrator | — (chỉ giao việc) | `kb_search` (đọc); `send_chat_message` (gateway gọi sau `aggregate`); `schedule_job` (UC-06, chỉ tạo job `pending_approval`) | Không ghi vào hệ thống nghiệp vụ |
| phòng ban | Chỉ action khai trong `actions:` của `agent.yaml`; `validate` từ chối action lạ | Chỉ tool trong `tools:` | Tool ghi nằm trong `approval_tools:`, tạo phiếu `pending_approval`, không chi tiền |

Trước khi giao, `policy_check_dispatch` gọi `policy.check(identity, department, action)` (UC-09) cho từng subtask. Subtask bị từ chối thành `failed` với `policy_denied` và không tới agent.

**Thực thi và lỗi.**
- Subtask đã đủ phụ thuộc chạy song song bằng `Send`; mỗi subtask timeout 60 giây. Sau 3 phút kể từ lúc bắt đầu dispatch thì không giao thêm việc mới (các việc còn lại `skipped`); việc đang chạy vẫn được chờ tới timeout 60 giây của nó, nên một run có thể kéo dài tới khoảng 4 phút.
- Agent ném lỗi, treo hay trả sai kiểu thì chỉ subtask đó `failed`; subtask phụ thuộc vào nó (trực tiếp hay gián tiếp) chuyển `skipped` kèm lý do. Subtask phụ thuộc một việc đang `waiting_approval` cũng `skipped` cho tới khi có cơ chế resume.
- **Giới hạn timeout:** Python không dừng được luồng đang chạy. Agent quá 60 giây bị báo `failed` (`tool_timeout`, `retryable=False`) nhưng lời gọi của nó vẫn có thể chạy tiếp ngầm và hoàn tất một thao tác ghi. Vì vậy không tự retry subtask timeout; tool ghi phải idempotent hoặc đi qua phiếu `pending_approval`.
- Lỗi khi gọi `policy.check` (exception) được coi là từ chối (fail closed): subtask `failed` với `policy_denied`, lý do `policy check error`.
- `aggregate` liệt kê phần đã xong, đang chờ duyệt (kèm mã duyệt), bị lỗi (kèm lý do) và bỏ qua.

**Coordination trace.** Mỗi run có một span `dispatch` (agent `orchestrator`, input là danh sách subtask và các tầng topo, output là trạng thái từng subtask). Mỗi subtask đã giao có span con `agent:<dept>` với `agent`, `input` (`subtask`, `identity`), `output` (`SubtaskResult`) và `duration_ms`; mỗi lần kiểm quyền có span `policy`. `opsagent.graph.trace_check.check_coordination_trace` kiểm đủ trường.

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
