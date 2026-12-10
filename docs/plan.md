# Kế hoạch đồ án cuối kỳ — Nhóm 18: Business Ops Agent

> Đề tài 07 (SE373). Rubric v3: 1,5đ/UC, trần Phần II 7,5đ; Phần mềm ≤ 2,5đ; phải phủ đủ K1–K8.
> Nhánh: `main` = đồ án; `baitap/*` = bài tập tuần (không trộn).

## 0. Thông tin thành viên Nhóm 18

| # | GitHub | Họ và tên *(cần điền trước khi nộp)* | MSSV *(cần điền trước khi nộp)* | UC phụ trách | Reviewer chéo |
|---|---|---|---|---|---|
| 1 | `CallMeeTiiu` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-01`, `UC-09` | `huynhhoangtuvan-ops` (UC-01), `truongto1110` (UC-09) |
| 2 | `phuocthuan123vt` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-02` | `ngocxuyen0629` |
| 3 | `truongto1110` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-03` | `CallMeeTiiu` |
| 4 | `huynhhoangtuvan-ops` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-04` | `CallMeeTiiu` |
| 5 | `ngocxuyen0629` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-06` | `phuocthuan123vt` |

## 1. Bộ use case đã chốt (6 UC — dư 1 UC dự phòng)

| UC | Tên | Mảng K | Chủ UC | Reviewer |
|---|---|---|---|---|
| UC-01 | Orchestrator định tuyến và tách việc liên phòng ban | K1, K5, K6 | CallMeeTiiu | huynhhoangtuvan-ops (chủ UC-04) |
| UC-02 | Hỏi đáp SOP và quy định nội bộ có trích dẫn | K3 | phuocthuan123vt | ngocxuyen0629 (chủ UC-06) |
| UC-03 | HR: đơn nghỉ phép và rà soát chấm công | K2, K5 | truongto1110 | CallMeeTiiu (chủ UC-09) |
| UC-04 | Kế toán: đọc hoá đơn, đối chiếu 3 bên, bút toán đề xuất | K1, K5, K8 | huynhhoangtuvan-ops | CallMeeTiiu (chủ UC-01) |
| UC-06 | Báo cáo định kỳ theo lịch, tổng hợp nhiều phòng ban | K4, K5, K7 | ngocxuyen0629 | phuocthuan123vt (chủ UC-02) |
| UC-09 | Phân quyền theo phòng ban, chống giả mạo, audit log | K6, K8 | CallMeeTiiu | truongto1110 (chủ UC-03) |

Reviewer đi theo cặp: UC-01 ↔ UC-04, UC-02 ↔ UC-06, UC-03 ↔ UC-09. Reviewer đọc spec và review PR của UC kia.
CallMeeTiiu giữ 2 UC (UC-01, UC-09); UC thứ 6 là dự phòng — nếu một UC hỏng vẫn còn đủ 5 UC để nộp.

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

## 5. Lộ trình (hạn nộp: 06/12/2026)

Theo slide "Đồ án cuối kỳ · Lộ trình" (07/10/2026): 3 phase, cuối mỗi phase gắn tag trên repo và nộp video demo ngắn; mỗi phase chỉ dùng kiến thức đã học đến lúc đó. Ticket chi tiết ở [backlog.yaml](backlog.yaml) (GitHub Project #18).

| Phase | Thời gian | Đầu ra bắt buộc | Tag |
|---|---|---|---|
| 1 · Bootstrap dự án | 07/10–27/10 (buổi 1–5) — **đã quá hạn, làm bù tuần 8** | Repo, CI; codebase ứng dụng + agent; agent loop ≥ 2 tool, 1 skill, log từng bước; 1 UC chạy từ ứng dụng tới agent (UC-03); ≥ 10 eval case | `v0.1-phase1` |
| 2 · Mở rộng năng lực | 28/10–10/11 (buổi 6–8) | RAG có trích dẫn (UC-02); lưu state, dừng rồi chạy tiếp, nén context; workflow LangGraph có bước người duyệt; ≥ 3 UC chạy được | `v0.2-phase2` |
| 3 · Hoàn thiện và nộp | 11/11–06/12 (buổi 9–11) | Eval đầy đủ + regression; multi-agent / MCP; kiểm thử an toàn, xem được trace; ≥ 5 UC phủ K1–K8; báo cáo kỹ thuật; video ≤ 15 phút | `v1.0` |

## 6. Phân công phần chung

Lấy theo [backlog.yaml](backlog.yaml); đổi người thì sửa ở đó rồi chạy `scripts/gh_backlog.py`.

| Phần chung | Phase | Phụ trách |
|---|---|---|
| Contracts, template spec UC (`docs/contracts.md`, `docs/uc/`) | 1 | CallMeeTiiu |
| Agent loop harness — 5 điều kiện dừng và bàn giao (`core/loop.py`) | 1 | CallMeeTiiu |
| Thư viện core — schemas, LLM wrapper, structured output tự sửa | 1 | huynhhoangtuvan-ops |
| Tool registry — schema, kiểm quyền, timeout, trạng thái rõ ràng | 1 | huynhhoangtuvan-ops |
| Schema SQLite các hệ thống giả lập và `seed.py` | 1 | huynhhoangtuvan-ops |
| Trace JSONL và audit log append-only | 1 | ngocxuyen0629 |
| CI kiểm tra vòng 1 | 1 | ngocxuyen0629 |
| Eval runner chung `python -m evals.run` | 1 | ngocxuyen0629 |
| Hồ sơ công ty Gỗ Mộc (`data/company/`) | 1 | truongto1110 |
| Backend FastAPI + SSE (codebase ứng dụng Phase 1) | 1 | CallMeeTiiu |
| Tag + video demo mỗi phase | 1, 2 | CallMeeTiiu |
| Context compaction và session state | 2 | ngocxuyen0629 |
| Kho tri thức 25 tài liệu có metadata | 2 | phuocthuan123vt |
| MCP server nền + chuyển HR tools sang MCP | 3 | CallMeeTiiu |
| `ledger_mcp`, `inventory_mcp`, `crm_mcp` | 3 | huynhhoangtuvan-ops |
| Telegram bot (adapter, nút Duyệt/Từ chối, gửi báo cáo) | 3 | truongto1110 |
| Gateway Telegram và ánh xạ `Identity` | 3 | truongto1110 |
| Web app quản trị (theo dõi run, audit, trace, sơ đồ agent) | 3 | phuocthuan123vt |
| Web: hàng đợi phê duyệt | 3 | huynhhoangtuvan-ops |
| Web: quản lý job theo lịch, dashboard eval | 3 | ngocxuyen0629 |
| Bộ case tấn công chung, eval lần 1 và lần 2 + báo cáo regression | 3 | ngocxuyen0629 |
| README, `.env.example`, `AGENTS.md` hoàn chỉnh | 3 | truongto1110 |
| Trace mẫu cho từng UC | 3 | ngocxuyen0629 |
| Báo cáo kỹ thuật | 3 | CallMeeTiiu (mỗi người viết phần UC của mình) |
| Bảng phân công, minh bạch AI, trích dẫn; video ≤ 15 phút | 3 | phuocthuan123vt |
| Cải tiến theo eval lần 1; chuẩn bị vấn đáp | 3 | Cả nhóm |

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
