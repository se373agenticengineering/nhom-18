# Slide trình bày & Kịch bản bảo vệ Nhóm 18 (issue #96)

Thư mục này chứa bộ slide trình bày chung cho cả **vòng pool** và **vòng cả lớp** của đồ án **Business Ops Agent (Công ty TNHH Cà phê Gỗ Mộc)** — SE373 Nhóm 18.

## 1. Cách mở và trình chiếu

- Mở trực tiếp file [nhom-18-presentation.html](nhom-18-presentation.html) trên trình duyệt (Chrome / Edge / Firefox).
- **Điều khiển:**
  - `→` / `Space` / `PageDown`: sang slide kế tiếp.
  - `←` / `PageUp`: quay lại slide trước.
  - `P`: chuyển nhanh giữa **Chế độ Vòng cả lớp (14 slide)** và **Chế độ Vòng Pool (10 slide cốt lõi)**.
  - Nút **Xuất PDF** (hoặc `Ctrl+P`, chọn *Save as PDF*, bật *Background graphics*): xuất thành file PDF 16:9 để nộp hoặc chiếu dự phòng.
- Hoạt động bình thường ngay cả khi **không có mạng Internet** (tự động chuyển sang biểu đồ thanh nội bộ khi không tải được Chart.js CDN và dùng font hệ thống thay cho Google Fonts; đã kiểm chứng chạy offline không lỗi JS).

## 2. Phân công người trình bày & phân bổ thời gian

Mỗi thành viên trực tiếp trình bày Use Case mình sở hữu (đúng yêu cầu của issue `#96` và rubric vấn đáp):

| Slide | Nội dung | Người trình bày | Vòng Pool (~9 phút) | Vòng Cả lớp (~14 phút) |
|---|---|---|---|---|
| 1 | Bìa & Tổng quan dự án | `CallMeeTiiu` | 0:45 | 1:00 |
| 2 | Bài toán Công ty Gỗ Mộc & 3 ranh giới | `CallMeeTiiu` | *(ẩn ở Pool)* | 1:00 |
| 3 | Kiến trúc `agent = model + harness` (7 lớp) & K1–K8 | `CallMeeTiiu` | 1:00 | 1:15 |
| 4 | UC-01: Orchestrator định tuyến & DAG | `CallMeeTiiu` | 1:00 | 1:15 |
| 5 | UC-02: Hybrid RAG SOP có trích dẫn | `phuocthuan123vt` | 1:15 | 1:30 |
| 6 | UC-03: HR đơn nghỉ phép, Skill & Chấm công | `truongto1110` | 1:15 | 1:30 |
| 7 | UC-04: Kế toán OCR, đối chiếu 3 bên & Guardrails | `huynhhoangtuvan-ops` | 1:00 | 1:15 |
| 8 | UC-06: Báo cáo định kỳ, Checkpoint & Validator | `ngocxuyen0629` | 1:00 | 1:15 |
| 9 | UC-09: Phân quyền 2 tầng, Chống giả mạo & Audit | `CallMeeTiiu` | 0:45 | 1:00 |
| 10 | Kết quả Eval 178 case & Regression (`#75–#79`) | `ngocxuyen0629` | 0:45 | 1:00 |
| 11 | Bộ case tấn công 5 nhóm (mục 4.3) | `ngocxuyen0629` / `CallMeeTiiu` | *(ẩn ở Pool)* | 0:45 |
| 12 | Kịch bản Demo Web + Telegram + Trace/Audit | `phuocthuan123vt` | *(ẩn ở Pool)* | 0:45 |
| 13 | Giới hạn hệ thống & Minh bạch AI | `phuocthuan123vt` | *(ẩn ở Pool)* | 0:45 |
| 14 | Bảng tra nhanh 3 câu vấn đáp & Q&A | Cả nhóm | 0:30 + Q&A | 0:30 + Q&A |

## 3. Tài liệu chuẩn bị vấn đáp chi tiết theo từng UC

- **UC-02 (`phuocthuan123vt`):** [docs/uc/UC-02-demo.md](../uc/UC-02-demo.md) (PR `#164`)
- **UC-03 (`truongto1110`):** [docs/reports/UC-03-van-dap.md](../reports/UC-03-van-dap.md) (issue `#96`, PR `#184`)
- **UC-06 (`ngocxuyen0629`):** [docs/reports/UC-06-van-dap.md](../reports/UC-06-van-dap.md) (PR `#168`)
- **UC-01 & UC-09 (`CallMeeTiiu`) và UC-04 (`huynhhoangtuvan-ops`):** Có thể bổ sung ghi chú chi tiết theo cùng khung mục của UC-03 / UC-06; khung 3 câu phân loại đã tổng hợp sẵn tại Slide 4, 7, 9 và 14.

## 4. Checklist tập trình bày trước nhóm (Acceptance Criteria của #96)

- [ ] `CallMeeTiiu` tập trình bày UC-01, UC-09 và kiến trúc chung ≥ 1 lần trước nhóm
- [ ] `phuocthuan123vt` tập trình bày UC-02, giới hạn & minh bạch AI ≥ 1 lần trước nhóm
- [ ] `truongto1110` tập trình bày UC-03 (kèm demo HITL/chấm công) ≥ 1 lần trước nhóm
- [ ] `huynhhoangtuvan-ops` tập trình bày UC-04 (kèm guardrails/OCR) ≥ 1 lần trước nhóm
- [ ] `ngocxuyen0629` tập trình bày UC-06 và kết quả eval/regression ≥ 1 lần trước nhóm
