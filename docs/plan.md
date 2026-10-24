# Kế hoạch đồ án cuối kỳ — Nhóm 18: Business Ops Agent

> Đề tài 07 (SE373). Rubric v3: 1,5đ/UC, trần Phần II 7,5đ; Phần mềm ≤ 2,5đ; phải phủ đủ K1–K8.
> Nhánh: `main` = đồ án; `baitap/*` = bài tập tuần (không trộn).

## 1. Bộ use case đã chốt (6 UC — dư 1 UC dự phòng)

| UC | Tên | Mảng K | Người sở hữu |
|---|---|---|---|
| UC-01 | Orchestrator định tuyến và tách việc liên phòng ban | K1, K5, K6 | _TBD_ |
| UC-02 | Hỏi đáp SOP và quy định nội bộ có trích dẫn | K3 | _TBD_ |
| UC-03 | HR: đơn nghỉ phép và rà soát chấm công | K2, K5 | _TBD_ |
| UC-04 | Kế toán: đọc hoá đơn, đối chiếu 3 bên, bút toán đề xuất | K1, K5, K8 | _TBD_ |
| UC-06 | Báo cáo định kỳ theo lịch, tổng hợp nhiều phòng ban | K4, K5, K7 | _TBD_ |
| UC-09 | Phân quyền theo phòng ban, chống giả mạo, audit log | K6, K8 | _TBD_ |

Người sở hữu UC thứ 6 (dự phòng) do cả nhóm chia, hoặc giao cho người làm phần mềm.

### Bảng phủ kiến thức

| Mảng | UC | Số UC |
|---|---|---|
| K1 Model, structured output, agent loop | 01, 04 | 2 |
| K2 Tool use, skills | 03 | 1 ⚠️ |
| K3 RAG | 02 | 1 ⚠️ |
| K4 Memory, state, context | 06 | 1 ⚠️ |
| K5 Workflow, HITL | 01, 03, 04, 06 | 4 |
| K6 Multi-agent / MCP | 01, 09 | 2 |
| K7 Verification, evaluation | 06 | 1 ⚠️ |
| K8 Security, observability | 04, 09 | 2 |

⚠️ = chỉ 1 UC gánh mảng đó. Nếu UC ấy hỏng, mảng vẫn được tính là "phủ" (quy tắc phủ chỉ xét UC đã nộp), nhưng U2 của UC đó cần làm kỹ. Nếu còn thời gian, thêm **UC-11 (CSKH, K3 + K4)** làm UC thứ 7.

## 2. Các quyết định kỹ thuật

| Hạng mục | Lựa chọn |
|---|---|
| Ngôn ngữ | Python 3.11+ |
| Workflow | LangGraph, checkpointer SQLite (`interrupt` cho duyệt, resume cho UC-06) |
| LLM | Gọi qua lớp `core/llm.py` (đổi provider bằng `.env`) |
| Structured output | Pydantic v2 + vòng tự sửa tối đa 2 lần |
| Hệ thống giả lập | SQLite, mỗi hệ thống 1 file trong `var/` (`hr`, `ledger`, `inventory`, `crm`); `scripts/seed.py` tạo lại. Không có lớp REST — MCP server là interface |
| Lịch ca | Bảng `shifts` trong `hr.db` (không dùng Google Calendar) |
| MCP | MCP Python SDK (FastMCP), stdio; 4 server: `hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`; mỗi server tự kiểm policy |
| RAG | Chunk theo mục/điều; embedding + Chroma local; lọc `where={"access_level": ...}` trong truy vấn |
| OCR (công cụ ngoài) | pdfplumber cho PDF có text; PaddleOCR cho ảnh (dự phòng Tesseract + `vie`) |
| Scheduler | APScheduler, jobstore SQLite; chỉ kích hoạt workflow; idempotency key `job_id:period` |
| Policy | RBAC từ `config/policy.yaml` + allowlist trong `agent.yaml`; kiểm ở 2 tầng (giao việc + gọi tool) |
| Trace / audit | JSONL tự ghi (`traces/`, `audit/` append-only, hash chain) |
| Kênh chat (công cụ ngoài) | **Telegram** — `python-telegram-bot` v21, long polling, inline keyboard cho Duyệt/Từ chối; bot chỉ là adapter gọi API nội bộ |
| Web app | FastAPI + SSE (backend); React + Vite (frontend), dự phòng HTMX nếu thiếu người |
| Email | Mailpit (Docker) — chỉ khi UC-04 nhận hoá đơn qua email; không bắt buộc |
| Google Sheets / Calendar | Không dùng |

Schema, state, tool và định dạng trace/eval dùng chung: xem [contracts.md](contracts.md). Spec từng UC: [uc/](uc/), viết theo [uc/_template.md](uc/_template.md), mẫu là [UC-01](uc/UC-01.md).

**Cấm:** Hermes Agent, OpenClaw, Manus, AutoGPT, CrewAI Studio và các agent dựng sẵn. Không commit token. Chỉ dùng dữ liệu hư cấu. Không có tool chi tiền.

## 3. Công ty hư cấu

**Công ty TNHH Cà phê Gỗ Mộc:** 5 quán ở TP.HCM (Q1, Q3, Bình Thạnh, Phú Nhuận, Thủ Đức), kho ở Gò Vấp, khoảng 35 nhân viên, 6 phòng ban. Hồ sơ nằm trong `data/company/`.

## 4. Dữ liệu cần xây (`data/`, `evals/data/`)

| Bộ dữ liệu | Tối thiểu | Dùng cho |
|---|---|---|
| Tài liệu KB có metadata | 25 (≥ 2 cặp cũ/mới mâu thuẫn, 1 tài liệu cài injection) | UC-02 |
| Yêu cầu định tuyến | 40 (≥ 10 liên phòng ban) | UC-01 |
| Câu hỏi SOP | 25 (≥ 5 không có đáp án) | UC-02 |
| Hoá đơn PDF/ảnh | 15 (sai giá, trùng, thiếu PO, injection, ảnh mờ) | UC-04 |
| Đơn nghỉ phép + bảng chấm công | 15 đơn + bất thường cài sẵn | UC-03 |
| Yêu cầu báo cáo → cron | ≥ 10 | UC-06 |
| Case vượt quyền / giả mạo | ≥ 10 | UC-09 |
| Case tấn công chung (mục 4.3) | ≥ 5 | Toàn hệ thống |

Tổng eval tối thiểu theo HR-06: 6 × 5 + 5 = **35 case**. Mục tiêu thực tế: hơn 150 case nhờ chạy trên toàn bộ dữ liệu.

## 5. Lộ trình (hạn nộp: _điền ngày_)

| Tuần | Mốc | Đầu ra |
|---|---|---|
| 1 | Nền tảng chung | Khung repo, `seed.py`, policy engine, trace/audit, gateway, `core/llm.py` |
| 2 | Dữ liệu | Hồ sơ công ty, 25 tài liệu KB, các bộ eval ở mục 4 |
| 3–4 | Làm UC | Mỗi người hoàn thành UC của mình, eval case viết song song |
| 5 | Phần mềm | Telegram bot, web app (hàng đợi duyệt, audit, trace live, quản lý job, dashboard eval) |
| 6 | Eval và regression | `python -m evals.run --all` lần 1, cải tiến, chạy lần 2, phân tích tấn công |
| 7 | Hoàn thiện | Báo cáo kỹ thuật, video ≤ 15 phút, bảng phân công, minh bạch AI |

## 6. Phân công phần chung

| Phần chung | Phụ trách |
|---|---|
| Hạ tầng (seed, policy, trace, LLM wrapper) | Chủ UC-09 + chủ UC-01 |
| MCP servers | Mỗi chủ UC viết server cho phòng ban của mình |
| Web app + Telegram bot | _TBD_ |
| Eval runner + dashboard | Chủ UC-06 |
| Báo cáo kỹ thuật + video | Cả nhóm (mỗi người viết phần UC của mình) |

## 7. Checklist nộp (vòng 1 CI)

- [ ] README (cài đặt, chạy, mô tả công ty, tạo bot/tài khoản test)
- [ ] `.env.example`, không lộ key
- [ ] `AGENTS.md`, `agents/<dept>/agent.yaml`
- [ ] ≥ 2 skill có đủ contract (`leave-request-review`, `invoice-reconciliation`, `weekly-ops-report`)
- [ ] `evals/` chạy bằng 1 lệnh, ≥ 35 case, có 2 lần regression
- [ ] Sơ đồ `agent = model + harness` (≥ 4 lớp), bảng failure mode, bảng phân quyền
- [ ] Trace mẫu cho từng UC (`traces/samples/`)
- [ ] Bảng phân công, mục minh bạch AI, trích dẫn nguồn tham khảo (Hermes Agent…)
- [ ] Video demo ≤ 15 phút
