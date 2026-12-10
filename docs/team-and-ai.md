# Bảng phân công, minh bạch sử dụng AI và trích dẫn

Bảng dưới lấy theo assignee của các issue trên GitHub Project "Nhóm 18 — Business Ops Agent" (cập nhật 2026-12-10).
Hai issue giao cho cả nhóm, mỗi người làm phần thuộc UC của mình: #78 (cải tiến theo kết quả eval lần 1) và
#96 (chuẩn bị trình bày và vấn đáp).

## 1. Thành viên

| GitHub | Họ tên |
|---|---|
| CallMeeTiiu | Nguyễn Xuân Nhật Tân (trưởng nhóm) |
| phuocthuan123vt | Lý Phước Thuận |
| ngocxuyen0629 | Trần Thị Ngọc Xuyến |
| huynhhoangtuvan-ops | Huỳnh Hoàng Tứ Văn |
| truongto1110 | Tô Quang Trường |

## 2. Người sở hữu use case

| UC | Nội dung | Chủ UC | Issue |
|---|---|---|---|
| UC-01 | Orchestrator định tuyến, tách việc liên phòng ban, coordination trace | CallMeeTiiu | #22–#27, #88 |
| UC-02 | Hỏi đáp SOP và quy định nội bộ có trích dẫn (RAG) | phuocthuan123vt | #28–#33, #89 |
| UC-03 | HR: đơn nghỉ phép có phê duyệt, rà soát chấm công | truongto1110 | #34–#40, #90 |
| UC-04 | Kế toán: đọc hoá đơn, đối chiếu 3 bên, bút toán đề xuất | huynhhoangtuvan-ops | #41–#47 |
| UC-06 | Báo cáo định kỳ theo lịch, tổng hợp nhiều phòng ban | ngocxuyen0629 | #48–#55 |
| UC-09 | Phân quyền theo phòng ban, chống giả mạo, audit log | CallMeeTiiu (gateway Telegram: truongto1110) | #56–#62 |

Ghi chú UC-09: policy engine RBAC (#128) đã merge rồi bị revert ở #165 ngày 2026-12-03, được đưa lại qua #166 và
bộ case cùng API tra cứu audit qua #140, cả hai merge ngày 2026-12-04; gateway Telegram (#150) merge ngày 2026-12-03.
Các issue #56–#62 đã đóng.

## 3. Harness và phần mềm dùng chung

| Phần | Người phụ trách | Issue |
|---|---|---|
| Bootstrap repo, contracts dùng chung, template spec UC | CallMeeTiiu | #12, #13 |
| Agent loop harness (5 điều kiện dừng, bàn giao) | CallMeeTiiu | #86 |
| Core: schemas, LLM wrapper, structured output tự sửa | huynhhoangtuvan-ops | #14 |
| Trace JSONL và audit log append-only | ngocxuyen0629 | #15 |
| Schema SQLite hệ thống giả lập, seed | huynhhoangtuvan-ops | #16 |
| Tool registry (schema, kiểm quyền, timeout) | huynhhoangtuvan-ops | #17 |
| CI | ngocxuyen0629 | #18 |
| Context compaction và session state | ngocxuyen0629 | #87 |
| Backlog GitHub Project và script đồng bộ | CallMeeTiiu | #97 |
| Dữ liệu công ty hư cấu | truongto1110 | #19, #20 |
| Kho tri thức nội bộ (27 tài liệu có metadata) | phuocthuan123vt | #21 |
| MCP server nền, HR tools qua MCP | CallMeeTiiu | #91, #92 |
| ledger / inventory / crm MCP | huynhhoangtuvan-ops | #93 |
| Eval runner chung, case tấn công, chạy eval và regression | ngocxuyen0629 | #51, #75–#77, #79 |
| Telegram bot (adapter, nút duyệt, gửi báo cáo) | truongto1110 | #63–#66 |
| Web: backend FastAPI và SSE | CallMeeTiiu | #68 |
| Web: theo dõi run, audit/trace, sơ đồ đội agent | phuocthuan123vt | #67, #69, #71, #74 |
| Web: hàng đợi phê duyệt | huynhhoangtuvan-ops | #70 |
| Web: quản lý job, dashboard eval | ngocxuyen0629 | #72, #73 |
| README, .env.example, AGENTS.md | truongto1110 | #81 |
| Trace mẫu từng UC | ngocxuyen0629 | #82 |
| Báo cáo kỹ thuật, tag và video từng phase | CallMeeTiiu | #80, #83, #94, #95 |
| Bảng phân công, minh bạch AI, video demo cuối | phuocthuan123vt | #84, #85 |

## 4. Minh bạch sử dụng AI

Quy định trong AGENTS.md: không dùng sản phẩm agent dựng sẵn (Hermes, OpenClaw, Manus, AutoGPT, CrewAI Studio…);
agent của đồ án tự viết trên LangGraph. Công cụ AI chỉ dùng để hỗ trợ viết code, tài liệu và review.
Mọi thay đổi vào `main`, kể cả phần có AI hỗ trợ, đi qua PR và CI (ruff, pytest, gitleaks). Nhóm thống nhất mỗi PR
cần 2 người duyệt trước khi merge; đây là quy ước của nhóm, GitHub chưa bật branch protection để bắt buộc.
Một số thành phần có thêm dòng `AI:` trong `docs/design-notes.md`; bảng dưới là phần khai báo chính.

Mỗi thành viên tự điền phần của mình theo mẫu: công cụ, phần việc, cách kiểm chứng.

| Thành viên | Công cụ | Phần việc có AI hỗ trợ | Cách kiểm chứng |
|---|---|---|---|
| phuocthuan123vt | Claude Code | Viết nháp code RAG (chunker, BM25, hybrid retrieval, validator trích dẫn), scorer eval UC-02, các màn hình web #69 #71 #74; soạn nháp review PR | Tự đọc lại toàn bộ diff; test đơn vị cho từng module; chạy eval UC-02 trên 31 case và đối chiếu thủ công các case trượt; nội dung kho tri thức do người viết và rà lại số liệu với `data/company` |
| CallMeeTiiu | Claude Code | UC-01 (router, dispatch DAG), UC-09, agent loop harness, web chat nối UC-04/UC-06, soạn nháp review PR | Tự đọc lại diff; chạy pytest, ruff, eval UC-01 với Gemma 4 26B; bấm thử trên trình duyệt |
| ngocxuyen0629 | Claude Code | UC-06 (NL → `ScheduledJob`, scheduler, workflow báo cáo có checkpoint, validator số liệu, skill `weekly-ops-report`), runner eval chung và scorer UC-03/UC-06, bộ case tấn công chung (#76), trace/audit, CI, context compaction, web quản lý job (#72) và dashboard eval (#73), soạn nháp review PR | Tự đọc lại toàn bộ diff; chạy `pytest`, `ruff`, `scripts/check_skills.py`, `python -m evals.run --check` và eval UC-06; so hồi quy giữa các lần chạy eval; viết test cho từng lỗi đã sửa; sửa theo review trên PR |
| huynhhoangtuvan-ops | Antigravity (coding agent) | Core & hạ tầng dùng chung (#14, #16, #17: schemas, LLM wrapper, structured output, schema/seed SQLite, ToolRegistry), luồng kế toán UC-04 (`src/opsagent/finance/`, `skills/invoice-reconciliation/`, `evals/scorers/uc_04.py`, `evals/cases/UC-04/`), MCP servers (#93: `ledger_mcp`, `inventory_mcp`, `crm_mcp`), hàng đợi phê duyệt Web (#70: `src/opsagent/api/approvals.py`, `src/opsagent/api/runs_app.py`) và chỉnh sửa giao diện Web (`web/`), soạn nháp review và sửa theo review PR | Tự đọc lại toàn bộ diff; kiểm tuân thủ `AGENTS.md` và `contracts.md`; chạy `ruff`, `scripts/check_skills.py`, `pytest`, `python -m evals.run --uc UC-04` và bấm kiểm thử trực tiếp trên trình duyệt |
| truongto1110 | Antigravity (coding agent) | Dữ liệu công ty hư cấu (`data/company/`), luồng HR UC-03 (`src/opsagent/hr/`), gateway Telegram (`src/opsagent/gateway/telegram.py`), Telegram bot: adapter, nút duyệt, thông báo (`src/opsagent/bot/`, `src/opsagent/api/approvals.py`) | Tự đọc lại toàn bộ diff; kiểm tuân thủ `AGENTS.md` và `contracts.md`; chạy `pytest`, `python -m evals.run --uc UC-03`, `ruff`, `scripts/check_skills.py`; sửa theo review trên PR |

Mô hình ngôn ngữ chạy bên trong sản phẩm (LLM của agent) cấu hình qua `LLM_PROVIDER` / `LLM_API_KEY` trong `.env`,
không phải công cụ hỗ trợ phát triển; xem README.

## 5. Trích dẫn

**Thư viện mã nguồn mở** (khai trong `pyproject.toml`): LangGraph và langgraph-checkpoint-sqlite, Pydantic, MCP Python SDK,
Chroma, APScheduler, SQLAlchemy, FastAPI, Uvicorn, HTTPX, python-telegram-bot, pdfplumber, PyYAML, tzdata, python-dotenv,
OpenAI Python SDK; nhóm `rag`: sentence-transformers (chạy embedding `BAAI/bge-m3`); nhóm `dev`: pytest, ruff.
Công cụ quét bí mật gitleaks chạy trong CI (`.github/workflows/ci.yml`), không khai trong `pyproject.toml`.

**Mô hình**: embedding BAAI/bge-m3 (cấu hình mặc định của UC-02).

**Thuật toán và tài liệu tham khảo**
- Reciprocal Rank Fusion: Cormack, Clarke, Büttcher (2009), "Reciprocal Rank Fusion outperforms Condorcet and individual rank learning methods", SIGIR.
- BM25: Robertson, Zaragoza (2009), "The Probabilistic Relevance Framework: BM25 and Beyond".
- Tài liệu chính thức của LangGraph, FastAPI, Model Context Protocol.
- Đề tài, rubric và slide môn SE373.

**Prompt**: prompt hệ thống của agent nằm trong `agents/<dept>/prompt.md` và `src/opsagent/rag/prompts/`, do nhóm tự viết.

**Dữ liệu**: toàn bộ dữ liệu công ty, nhân viên, hoá đơn, kho tri thức và case eval là hư cấu, do nhóm tạo cho đồ án
(`data/`, `evals/cases/`). Không dùng dữ liệu thật.
