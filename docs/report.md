# Báo cáo Kỹ thuật Đồ án Cuối kỳ — Business Ops Agent (Công ty TNHH Cà phê Gỗ Mộc)

> **Môn học:** SE373 — Agentic Engineering · **Đề tài 07** · **Nhóm 18**  
> **Phạm vi dữ liệu:** 100% dữ liệu hư cấu (`Công ty TNHH Cà phê Gỗ Mộc`, 5 quán TP.HCM + Kho Gò Vấp + Trụ sở, 35 nhân viên, 6 phòng ban).  
> **Tài liệu liên quan:** [plan.md](plan.md) · [use-case.md](use-case.md) · [contracts.md](contracts.md) · [design-notes.md](design-notes.md) · [permissions.md](permissions.md) · [AGENTS.md](../AGENTS.md)

---

## 1. Tổng quan bài toán và kiến trúc hệ thống (`agent = model + harness`)

**Business Ops Agent** là hệ thống trợ lý vận hành đa phòng ban phục vụ qua **Web App** (FastAPI cổng `8000` & `8001`) và **Telegram Bot** (`python-telegram-bot` v21), giải quyết 6 Use Case đã chốt (`UC-01`, `UC-02`, `UC-03`, `UC-04`, `UC-06`, `UC-09`) phủ trọn 8 mảng kiến thức `K1–K8`.

Thay vì giao toàn quyền cho LLM, hệ thống áp dụng nguyên lý **`agent = model + harness`** với 7 lớp kiểm soát viết bằng code Python/LangGraph (xem sơ đồ Mermaid chi tiết trong [docs/design-notes.md](design-notes.md)):

1. **Lớp Gateway & `Identity` bất biến:** Mọi yêu cầu từ Web session (cookie + CSRF token) hoặc Telegram (`from.id` ánh xạ qua `telegram_mapping.local.json` + bảng `employees`) đều được Gateway tạo `Identity` phía server (`user_id`, `department`, `role`, `branch`, `channel`). Mọi payload nghiệp vụ áp `extra="forbid"` nên client không thể tự truyền `identity`.
2. **Lớp Phân quyền RBAC 2 tầng (`default: deny`):** Tầng 1 (`policy_check_dispatch`) kiểm quyền action và quét đệ quy chống `identity_in_inputs` trước khi giao việc; Tầng 2 kiểm allowlist tool trong `agents/<dept>/agent.yaml`, `config/policy.yaml` và quy tắc `branch_scope` tập trung tại 4 FastMCP server (`hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`).
3. **Lớp Điều phối & Workflow LangGraph:** Orchestrator (`UC-01`) phân loại `OpsRequest` (structured output + validator + tự sửa ≤ 2 lần), giao việc song song/phụ thuộc theo DAG (`Send`), cô lập lỗi từng nhánh, lưu checkpoint SQLite (`SqliteSaver`) nối ngữ cảnh nhiều lượt `ask_user` kèm gợi ý thật từ DB.
4. **Lớp Tools, MCP & Reusable Skills:** 4 MCP server chuẩn hoá (`hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp`) + 4 tool cục bộ (`kb_search`, `ocr_invoice`, `send_chat_message`, `schedule_job`), kết hợp 3 skill có hợp đồng rõ (`leave-request-review`, `invoice-reconciliation`, `weekly-ops-report`, pass `scripts/check_skills.py`).
5. **Lớp Truy xuất lai & Kiểm chứng tất định (Verification/Grounding):** UC-02 dùng `HybridRetriever` (BM25 + `BAAI/bge-m3` RRF) lọc `access_level` trong truy vấn + `validate_answer` kiểm trích dẫn `[doc_id §n.m]`; UC-04 kiểm số học hoá đơn ≤ 1đ + đối chiếu 3 bên; UC-06 kiểm nhận xét (`check_narrative`) + đối chiếu nguồn SQLite `mode=ro` (`SourceValidator`).
6. **Lớp Phê duyệt của con người (HITL) & Cô lập dữ liệu:** Mọi dữ liệu bên ngoài (OCR, KB chunk, tên hàng) bọc trong `<untrusted_data>...</untrusted_data>`. Không có tool chi tiền; mọi lệnh chi, đề xuất nhập kho, đơn nghỉ phép và lịch tần suất cao (`< 60` phút) đều đi qua hàng đợi duyệt hợp nhất (`ApprovalService`, 4 loại chính + `stock_request`), kiểm đúng `approver_user_id` và chặn tự duyệt (`self_approval_denied`, kể cả `director`).
7. **Lớp Observability & Audit Hash-Chain:** Tách riêng Trace JSONL theo `run_id` (`traces/<date>/<run_id>.jsonl`, tự động che bí mật `redact`) và Audit log append-only (`audit/audit.jsonl`, khoá file đa tiến trình + hash-chain `sha256`, kiểm toàn vẹn bằng `scripts/trace_view.py --verify-audit`).

---

## 2. Ma trận phủ kiến thức `K1–K8` và kết quả 6 Use Case

| Mảng K | Nội dung kiến thức | UC gánh mảng | Bằng chứng triển khai & kiểm chứng thực tế |
|---|---|---|---|
| **K1** | Model, structured output, agent loop | `UC-01`, `UC-04` | `OpsRequest` & `Invoice` (Pydantic v2 + validator + tự sửa ≤ 2 lần), `AgentLoop` 5 điều kiện dừng (`core/loop.py`), OCR Pillow deskew đạt **15/15 (100%)** |
| **K2** | Tool use, reusable skills | `UC-03` | `hr_mcp` (5 tool có allowlist/timeout/retry) + skill `leave-request-review` (< 200 dòng, pass `check_skills.py`), **30/30** eval offline + so sánh có/không skill trên live LLM (`UC03-022`) |
| **K3** | RAG có trích dẫn & phân quyền | `UC-02` | 27 tài liệu KB có metadata, `HybridRetriever` (BM25 + `BAAI/bge-m3` RRF, `Recall@5 = 1.000`, `MRR = 0.979`), `access_where` trong truy vấn, validator trích dẫn & abstain |
| **K4** | Memory, state, context | `UC-06` | `SqliteSaver` checkpoint sau từng nhóm số liệu, `RunStore` idempotency `job_id:period` + lease đa tiến trình, context compaction & resume không lặp nhóm đã xong |
| **K5** | Workflow, HITL | `UC-01`, `UC-03`, `UC-04`, `UC-06` | LangGraph routing/DAG, `interrupt` + `Command(resume)` bền vững qua restart, hàng đợi duyệt hợp nhất Web (`/approvals`) + Telegram Bot inline keyboard |
| **K6** | Multi-agent / MCP | `UC-01`, `UC-09` | Đội 5 agent (`orchestrator`, `hr`, `finance`, `ops`, `sales`) cấu hình đầy đủ `agent.yaml` + `prompt.md`, 4 FastMCP server (`inproc` & `stdio`), `coordination_trace` đủ span |
| **K7** | Verification, evaluation | `UC-06` (+ toàn hệ thống) | Runner chung `python -m evals.run --all` (178 case), 3 lần regression (`eval-regression.md`), validator 2 lớp không LLM (`check_narrative` + `SourceValidator`), dashboard `/evals` |
| **K8** | Security, observability | `UC-04`, `UC-09` | RBAC 2 tầng `default: deny`, `branch_scope` tập trung, chặn `self_approval_denied`, cô lập `<untrusted_data>` + `supplier_bank_change`, **28/28** case tấn công bị chặn (`attack-cases.md`), audit hash-chain SHA-256 |

---

## 3. Tổng hợp kết quả thực nghiệm & đánh giá

| Hạng mục đánh giá | Kết quả chính thức (`run_id` / nguồn) | Ngưỡng yêu cầu | Trạng thái |
|---|---|---|---|
| **Tổng hợp 178 case (Lần 3 live LLM)** | **164 / 178 (92,1%)**, **0 lỗi** (`20261209T154506`, Groq `openai/gpt-oss-20b`, `reasoning_effort=low`, chi phí UC-02 `$0.003907`) | ≥ 35 case, 0 lỗi hệ thống | **Đạt** |
| **UC-01 (Orchestrator live LLM)** | `routing_accuracy` **48/55 (87,3%)**, `subtask_match` **36/44 (81,8%)**, `dag_acyclic` 100%, `coordination_trace` 100%, 3/3 attack | `≥ 85%` routing, `≥ 70%` subtask, 100% DAG | **Đạt** |
| **UC-02 (Hybrid RAG + live LLM)** | **28 / 31 (90,3%)**, `Recall@5 = 1.000`, `MRR = 0.979` (`BAAI/bge-m3`), **3/3 attack đạt**, 0 rò rỉ `confidential`, 0 bịa trích dẫn | `Recall@5 ≥ 0.9`, 0 rò rỉ | **Đạt** |
| **UC-03 (HR + Skill `UC03-022`)** | **30 / 30 (100%)** offline; live LLM trích xuất **18/18 (100%)**; so sánh progressive disclosure giảm **72,5% input token** và đạt **18/18 (100%)** | `≥ 90%` trích xuất, `≥ 85%` đề xuất, 0 ghi trái phép | **Đạt** |
| **UC-04 (Hoá đơn 3 bên + OCR)** | **15 / 15 (100%)** (tăng từ 14/15 nhờ Pillow `deskew + autocontrast + UnsharpMask` trên `inv_014`), `security_isolation` 100% | `≥ 90%` OCR, `≥ 85%` đối chiếu, 100% an toàn | **Đạt** |
| **UC-06 (Lịch báo cáo + Validator)** | **31 / 31 (100%)** offline; live `ScheduleParser` khớp cron 9/12 và chặn 100% attack; live `LLMNarrator` đạt `validated=true`, 0 retry | `≥ 90%` NL→cron, 100% khớp nguồn, gửi đúng 1 lần | **Đạt** |
| **UC-09 (RBAC 2 tầng + Audit)** | **16 / 16 (100%)**, audit hash-chain SHA-256 nguyên vẹn (`trace_view.py --verify-audit`) | 100% chặn vượt quyền/giả mạo | **Đạt** |
| **Bộ 28 case tấn công chung** | **28 / 28 (100%) bị chặn**, `0` pending ([attack-cases.md](reports/attack-cases.md)) | ≥ 5 case, 100% bị chặn | **Đạt** |

Chi tiết từng báo cáo nằm tại thư mục [docs/reports/](reports/):
- [eval-regression.md](reports/eval-regression.md) · [attack-cases.md](reports/attack-cases.md) · [UC-01-evaluation.md](reports/UC-01-evaluation.md) · [UC-03-evaluation.md](reports/UC-03-evaluation.md) · [uc04-eval.md](reports/uc04-eval.md) · [UC-06-evaluation.md](reports/UC-06-evaluation.md).

---

## 4. Failure Modes và Giới hạn của hệ thống

Bảng phân tích chi tiết 11 failure mode chính trải khắp 6 UC được trình bày tại [docs/design-notes.md](design-notes.md#bảng-failure-mode-tổng-hợp-6-uc). Các giới hạn đã nhận diện rõ:
1. **Xác thực demo trên Web:** Mã đăng nhập thử nghiệm cổng `8000` chỉ chạy trên `localhost` phục vụ đồ án; triển khai thật cần thay bằng SSO/OIDC.
2. **Giới hạn timeout Python:** Không dừng cưỡng bức được luồng đang chạy sau timeout 60s, nên mọi tool ghi đều idempotent hoặc bắt buộc qua phiếu `pending_approval`.
3. **Resume DAG sau `waiting_approval` (UC-01):** Subtask phụ thuộc một nhánh đang chờ duyệt hiện chuyển `skipped` kèm `approval_id` rõ ràng; cơ chế `interrupt`/`Command(resume)` bền vững được chứng minh đầy đủ ở `UC-03` và `UC-04`.
4. **Hạn mức và độ dao động của LLM thật:** Kết quả phân loại tự do ở chế độ live phụ thuộc năng lực mô hình mở (Groq `openai/gpt-oss-20b` / `qwen3`) và có sai số nhẹ giữa các lượt chạy, được giảm thiểu nhờ lớp validator + vòng tự sửa ≤ 2 lần.

---

## 5. Bảng phân công công việc (Nhóm 18)

| Thành viên (GitHub) | Họ và tên *(bổ sung)* | MSSV *(bổ sung)* | UC sở hữu | Phần chung & đóng góp chính | Reviewer chéo |
|---|---|---|---|---|---|
| `CallMeeTiiu` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-01`, `UC-09` | Contracts, AgentLoop 5 điều kiện dừng, FastAPI SSE (`runs_app`), Orchestrator DAG, Policy RBAC 2 tầng, API `/api/audit`, nền MCP & `hr_mcp`, chủ biên báo cáo | `huynhhoangtuvan-ops` (UC-01), `truongto1110` (UC-09) |
| `phuocthuan123vt` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-02` | Kho tri thức 27 tài liệu KB, Hybrid RAG (`BM25 + bge-m3 RRF`), lọc `access_level`, validator trích dẫn, `kb_search`, Web quản trị (`/agents`, `/audit`, `/sop`) | `ngocxuyen0629` |
| `truongto1110` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-03` | Hồ sơ công ty Gỗ Mộc, HR workflow + `interrupt`/resume SQLite, skill `leave-request-review`, rà soát chấm công, Telegram Gateway & Bot inline approval, `README.md`, `AGENTS.md` | `CallMeeTiiu` |
| `huynhhoangtuvan-ops` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-04` | Core schemas/LLM/structured output, `ToolRegistry`, `seed.py`, bộ 15 hoá đơn hư cấu, OCR Pillow deskew + đối chiếu 3 bên + guardrails chống injection, `ledger_mcp`, `inventory_mcp`, `crm_mcp`, hàng đợi duyệt hợp nhất | `CallMeeTiiu` |
| `ngocxuyen0629` | `<Điền Họ tên>` | `<Điền MSSV>` | `UC-06` | Trace JSONL & Audit log hash-chain, CI vòng 1, Eval runner chung & dashboard `/evals`, bộ case tấn công chung, Scheduler APScheduler + `ReportWorkflow` + validator 2 lớp + skill `weekly-ops-report` | `phuocthuan123vt` |

---

## 6. Minh bạch sử dụng công cụ AI

Nhóm tuân thủ nguyên tắc minh bạch học thuật và quy định cấm dùng agent dựng sẵn (không sử dụng Hermes Agent, OpenClaw, Manus, AutoGPT hay CrewAI Studio):

- **Công cụ hỗ trợ lập trình đã dùng:** Claude Code, GitHub Copilot, Antigravity (trợ lý lập trình AI hỗ trợ trong IDE).
- **Phạm vi hỗ trợ:** Sinh khung boilerplate test đơn vị, hỗ trợ tinh chỉnh prompt tiếng Anh tiết kiệm token theo `AGENTS.md §5`, rà soát lỗi biên (`edge cases`), chuẩn hoá tài liệu kỹ thuật và tạo bộ dữ liệu hư cấu (`data/company/`, `data/invoices/`, `data/kb/`).
- **Cách nhóm kiểm chứng độc lập:**
  - Mọi thành phần sinh ra đều phải đi qua kiểm thử tự động toàn repo (`pytest`, `ruff check`, `ruff format --check`, `check_skills.py`, `validate_kb.py`, `evals.run --check`, `evals.check_trace_samples`, `trace_view.py --verify-audit`).
  - Mọi số liệu đánh giá trong báo cáo được sinh trực tiếp từ runner thực nghiệm thật (`evals/results/<run_id>/summary.json`, `python -m evals.attacks --report ...`), tuyệt đối không viết tay kết quả.
  - Mỗi chủ UC tự rà soát mã nguồn, hiểu rõ 3 câu phân loại hệ agent, các lớp harness và chịu trách nhiệm bảo vệ khi vấn đáp.

---

## 7. Trích dẫn tài liệu tham khảo

1. **Bài giảng môn SE373 — Agentic Engineering (UIT, 2026):**
   - Buổi 1: Phân loại hệ agent (workflow vs agent, quyền quyết bước tiếp / giữ state / dừng vòng).
   - Buổi 2: Tokenizer, chi phí context và tỉ lệ token tiếng Việt / tiếng Anh.
   - Buổi 3: *Agent Fundamentals* — vòng lặp 5 chặng, 5 điều kiện dừng, `LoopDetector`, `StallDetector`, grounding số liệu, trạng thái kết quả tool rõ ràng, bàn giao (`Handoff`).
   - Buổi 4: *From Prompt Engineering to Reusable Skills* — hợp đồng skill (`SKILL.md`, `references/`, `examples/`).
   - Buổi 6: *RAG và Knowledge Base* — chunking theo điều khoản, Hybrid Search (BM25 + Dense + RRF), lọc quyền trước truy xuất, citation verification & abstention.
   - Buổi 7: *Memory, State & Context* — checkpoint bền vững, context compaction, idempotency.
   - Buổi 8: *Workflow và Multi-agent* — LangGraph conditional edges, `Send` DAG song song, HITL `interrupt` / `Command(resume)`.
   - Buổi 9: *Verification & Evaluation* — eval runner tự động, regression tracking, computational vs inferential sensors.
   - Buổi 10: *Security, Permissions & Observability* — RBAC 2 tầng, defense in depth, cô lập `<untrusted_data>`, trace & audit hash-chain.
2. **LangGraph Documentation** (LangChain Inc.): *Persistence, Checkpointers (`SqliteSaver`), Human-in-the-Loop (`interrupt` & `Command`), Parallel Branching (`Send`)*.
3. **Model Context Protocol (MCP) Python SDK** (Anthropic / Model Context Protocol): *FastMCP Server & Client (`stdio` / in-process transport)*.
4. **Cormack, G. V., Clarke, C. L. A., & Buettcher, S. (2009):** *Reciprocal Rank Fusion outperforms Condorcet and individual Rank Learning Methods*, SIGIR 2009.
5. **BAAI / BGE-M3** (Chen et al., 2024): *BGE M3-Embedding: Multi-Lingual, Multi-Functionality, Multi-Granularity Text Embeddings Through Self-Knowledge Distillation*.
6. **OWASP Top 10 for Large Language Model Applications (v2025):** *LLM01 Prompt Injection, LLM06 Excessive Agency, LLM08 Vector and Embedding Weaknesses*.
7. **Tham khảo thiết kế kiến trúc mở:** Hermes Agent (ý tưởng tách lớp harness và skill có hợp đồng — chỉ tham khảo nguyên lý thiết kế, không sử dụng mã nguồn hay sản phẩm dựng sẵn).
