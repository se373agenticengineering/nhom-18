# Ghi chú thiết kế

> Nơi gom **lý do thiết kế và nguồn tham khảo** của từng thành phần, để cuối kỳ ghép thành báo cáo kỹ thuật và để ôn vấn đáp.
> Code chỉ giữ comment ngắn mô tả hành vi; "vì sao" và "tham khảo từ đâu" ghi ở đây.

## Quy tắc ghi chú

1. **Khi nào ghi:** mỗi PR thêm hoặc đổi một lớp harness (tool, skill, retrieval, memory, state, workflow, verification, permission, logging, human approval, handoff, context) thì thêm / sửa mục tương ứng trong file này ngay trong PR đó.
2. **Mỗi mục một thành phần**, đặt dưới đúng lớp harness ở mục "Theo lớp harness". Dùng đúng khung 6 ý (thêm dòng **AI:** nếu có, xem quy tắc 5):
   - **Vấn đề:** failure mode cần chặn.
   - **Cách làm:** cơ chế, kèm đường dẫn file và tên hàm / class.
   - **Lý do chọn:** vì sao chọn cách này, phương án đã cân nhắc và bỏ.
   - **Nguồn:** slide buổi mấy, trang mấy; bài báo; tài liệu; dự án tham khảo (Hermes Agent…). Ghi đủ để mục trích dẫn của báo cáo lấy thẳng.
   - **Kiểm chứng:** tên test / eval case chứng minh.
   - **Giới hạn:** điều chưa làm được, rủi ro còn lại.
3. **Ngắn:** mỗi mục ≤ 20 dòng. Chi tiết dài thì link sang `docs/uc/UC-xx.md` hoặc `docs/contracts.md`.
4. **Ghi người viết** ở dòng đầu mỗi mục: `Chủ: <username GitHub> · UC-xx` (nhiều UC thì cách bằng dấu phẩy; thành phần không gắn UC nào thì ghi `· dùng chung`). Người cùng làm ghi dòng riêng `Cùng làm: <username> (<phần việc>)`. Hai dòng này dùng cho bảng phân công; tag UC dùng cho mục thiết kế từng UC.
5. **Dùng AI:** nếu phần code / thiết kế có AI hỗ trợ, ghi một dòng `AI:` (công cụ, phần việc, đã kiểm chứng thế nào) — gom thành mục minh bạch sử dụng AI.

## Ánh xạ sang báo cáo kỹ thuật

| Mục báo cáo (đề tài §7.2) | Lấy từ |
|---|---|
| Kiến trúc `agent = model + harness`, các lớp harness | Bảng "Theo lớp harness" + ý **Cách làm** |
| Thiết kế từng UC | `docs/uc/UC-xx.md` + các mục ở đây có `UC-xx` trên dòng `Chủ:` |
| Bảng failure mode và cơ chế giảm rủi ro | Ý **Vấn đề** + **Cách làm** + **Kiểm chứng** |
| Giới hạn của giải pháp | Ý **Giới hạn** |
| Tham khảo kiến trúc, trích dẫn | Ý **Nguồn** |
| Minh bạch sử dụng AI | Dòng **AI:** |
| Bảng phân công | Dòng **Chủ:** và **Cùng làm:** |

## Kiến trúc tổng thể `agent = model + harness`

Hệ thống tách bạch rõ lớp mô hình (LLM qua `opsagent.core.llm`) khỏi các lớp harness bằng code (≥ 6 lớp kiểm soát: Gateway/Identity, Policy RBAC 2 tầng, Workflow/State/Checkpointer, Tools/MCP & Skills, Retrieval/Verification/Grounding, và HITL Approval + Trace/Audit):

```mermaid
flowchart TD
    U["Người dùng (Web UI / Telegram Bot)"] --> GW["Lớp 1 · Gateway & Identity bất biến<br/>session cookie + CSRF / telegram_mapping + employees"]
    GW --> P1["Lớp 2 · Policy RBAC Tầng 1 (default: deny)<br/>policy_check_dispatch + quét identity_in_inputs"]
    P1 --> ORCH["Lớp 3 · Orchestrator & Workflow LangGraph<br/>classify → validate (≤2 retry) → DAG Send + SqliteSaver"]
    ORCH --> SOP["Nhánh SOP (UC-02)<br/>HybridRetriever (BM25+bge-m3 RRF) + lọc access_level"]
    ORCH --> AGT["Agent phòng ban (HR, Finance, Ops, Sales)<br/>agent.yaml allowlist + Skills + AgentLoop 5 điều kiện dừng"]
    ORCH --> SCH["Lớp Lập lịch (UC-06)<br/>ScheduleService 2 bước + APScheduler + ReportWorkflow"]
    AGT --> P2["Lớp 4 · Policy Tầng 2 & MCP Servers<br/>hr_mcp, ledger_mcp, inventory_mcp, crm_mcp + branch_scope"]
    SOP --> VER["Lớp 5 · Verification & Grounding (code)<br/>validate_citations, arithmetic ≤1đ, check_narrative, SourceValidator"]
    AGT --> VER
    SCH --> VER
    P2 --> HITL["Lớp 6 · HITL Approval & Cô lập dữ liệu<br/>untrusted_data, interrupt/Command(resume), chống tự duyệt"]
    HITL --> OBS["Lớp 7 · Observability & Audit<br/>Trace JSONL (redact) + Audit append-only SHA-256 hash-chain"]
    VER --> OBS
```

## Theo lớp harness

Mỗi lớp harness một dòng; thêm dòng khi thành phần đầu tiên của lớp đó có code. Mục chi tiết viết bên dưới bảng.

| Lớp | Thành phần | Code | Mục |
|---|---|---|---|
| loop / termination | Agent loop 5 chặng, 5 điều kiện dừng | `src/opsagent/core/loop.py`, `src/opsagent/core/stop.py` | [Agent loop](#agent-loop-và-điều-kiện-dừng) |
| verification | Grounding số liệu | `src/opsagent/core/grounding.py` | [Grounding](#grounding-số-liệu) |
| tools | Kết quả tool có trạng thái rõ | `src/opsagent/core/schemas.py` (`ToolResult`, `ErrorInfo`), `src/opsagent/core/tools.py` (`ToolRegistry`), `src/opsagent/core/loop.py` (`_execute`) | [Tool](#kết-quả-tool-có-trạng-thái-rõ) |
| handoff | Bàn giao cho người | `src/opsagent/core/loop.py` (`Handoff`) | [Bàn giao](#bàn-giao-cho-người) |
| context | Ngôn ngữ trong prompt & cô lập `<untrusted_data>` | `AGENTS.md`, `agents/*/prompt.md`, `src/opsagent/rag/tool.py` | [Ngôn ngữ](#ngôn-ngữ-trong-prompt) |
| retrieval | Chunk theo điều khoản, BM25 + dense (RRF), lọc quyền trong truy vấn, tool `kb_search` (UC-02) | `src/opsagent/rag/chunker.py`, `retriever.py`, `access.py`, `tool.py` | [Truy xuất lai và lọc quyền KB](#truy-xuất-lai-và-lọc-quyền-kb) |
| verification | Kiểm trích dẫn `sop_qa` (UC-02), kiểm số học hoá đơn (UC-04), kiểm số báo cáo (UC-06) | `src/opsagent/rag/citations.py`, `finance/schemas.py`, `scheduler/validator.py` | [Kiểm trích dẫn và đối chiếu nguồn](#kiểm-trích-dẫn-và-đối-chiếu-nguồn) |
| workflow | Định tuyến yêu cầu & gợi ý `ask_user` (UC-01) | `src/opsagent/graph/router.py`, `classify.py`, `validate.py`, `catalog.py` | [Định tuyến](#định-tuyến-yêu-cầu) |
| workflow | Điều phối subtask theo DAG (UC-01) | `src/opsagent/graph/dispatch.py`, `trace_check.py` | [Điều phối](#điều-phối-subtask-theo-dag) |
| verification | Eval định tuyến (UC-01) | `evals/scorers/uc_01.py` | [Eval định tuyến](#eval-định-tuyến) |
| skill / context | Skill `leave-request-review` & progressive disclosure (UC-03) | `skills/leave-request-review/SKILL.md`, `src/opsagent/hr/agent.py` (`HRAgent._extract`) | [Skill nghỉ phép](#skill-nghỉ-phép-và-progressive-disclosure) |
| state / memory | Checkpoint SQLite/Neon, lịch sử phiên chat `/assistant` (`ChatThreadStore`), idempotency `job_id:period` | `src/opsagent/core/checkpointer.py`, `api/chat_threads.py`, `hr/workflow.py`, `finance/workflow.py`, `graph/report.py` | [State và Checkpoint bền vững](#state-và-checkpoint-bền-vững) |
| permission | RBAC 2 tầng, `branch_scope` tập trung, kiểm quyền người nhận UC-06, chống tự duyệt | `config/policy.yaml`, `src/opsagent/policy/{engine,hooks}.py`, `mcp/*_mcp.py` | [Phân quyền 2 tầng và chống giả mạo](#phân-quyền-2-tầng-và-chống-giả-mạo) |
| human approval | Hàng đợi duyệt hợp nhất 4 loại, LangGraph `interrupt` / `Command(resume)` | `src/opsagent/api/approvals.py`, `scheduler/store.py`, `finance/guardrails.py` | [Phê duyệt HITL hợp nhất](#phê-duyệt-hitl-hợp-nhất) |
| logging | Trace JSONL che bí mật & Audit log append-only hash-chain SHA-256 | `src/opsagent/core/trace.py`, `src/opsagent/policy/audit.py`, `api/audit_routes.py`, `api/traces_routes.py` | [Trace và Audit hash-chain](#trace-và-audit-hash-chain) |
| verification / state | Kiểm chứng cam kết CSKH, cô lập `<untrusted_data>`, lưu bền SQLite và compaction nhiều lượt (UC-11) | `src/opsagent/cs/{classifier,validator,state,workflow}.py`, `skills/cs-inbox-triage/SKILL.md` | [Hộp thư CSKH nhiều lượt và compaction (UC-11)](#hộp-thư-cskh-nhiều-lượt-và-compaction-uc-11) |

---

### Agent loop và điều kiện dừng
Chủ: CallMeeTiiu · dùng chung

- **Vấn đề:** agent không có điểm dừng thì chi phí không có trần; lặp lại cùng một lời gọi; "trace rất bận nhưng không tiến"; tự tuyên bố xong khi chưa xong.
- **Cách làm:** `AgentLoop.run` chạy 5 chặng: dựng context → model đề xuất `tool_calls` → harness validate rồi gọi tool → ghi `ToolMessage` theo `tool_call_id` → xét dừng. Thứ tự kiểm: (0) cần người duyệt, xét cả lượt trước khi chạy tool → `needs_human`; (1) tiêu chí hoàn thành bằng predicate code → `done`; (2) `LoopDetector` so `(tool, args)`, kiểm trước khi chạy → `loop`; (3) `StallDetector` theo đại lượng tiến triển → `stalled`; (4) `Budget` vòng / token / thời gian / chi phí → `budget_exhausted`. Lỗi ngoài dự kiến → `error`.
- **Lý do chọn:** ngân sách kiểm cuối để mọi lỗi không bị báo nhầm là "hết ngân sách" và mất chẩn đoán. So action chứ không so observation; tool polling (`poll_tools`) và gọi lại sau lỗi `retryable` (tối đa `max_tool_retries`) được miễn. Kiểm lặp trước khi chạy để lời gọi trùng của tool ghi không thực thi lần nữa. Tự viết thay vì chỉ dùng `create_agent` + `ModelCallLimitMiddleware` vì framework không có phát hiện lặp / bế tắc.
- **Nguồn:** slide buổi 3 "Agent fundamentals": vòng lặp 5 chặng (tr. 10–11), ngân sách vòng lặp (tr. 15), 5 điều kiện dừng và checklist (tr. 33–35), phát hiện lặp, polling hợp lệ (tr. 39), bế tắc (tr. 40, 45), phân loại dừng bình thường / bất thường (tr. 42), tiêu chí hoàn thành khách quan (tr. 43–44), `LoopDetector` (tr. 46).
- **Kiểm chứng:** `tests/core/test_loop.py` — mỗi kiểu dừng một nhóm test; `test_budget_is_checked_last_so_loop_keeps_its_diagnosis`, `test_retry_after_retryable_error_is_not_a_loop`, `test_retryable_error_retries_are_capped`.
- **Giới hạn:** ngân sách chỉ kiểm sau mỗi vòng, một lời gọi model chạy lâu không bị cắt giữa chừng; đại lượng tiến triển do caller định nghĩa, không có mặc định tổng quát.

### Grounding số liệu
Chủ: CallMeeTiiu · dùng chung

- **Vấn đề:** agent bịa số tiền, ngày, ID không có trong dữ liệu (hallucination) — log vẫn sạch nên khó phát hiện.
- **Cách làm:** `unsourced_claims` trích số / ngày / giờ / ID trong câu trả lời và đối chiếu với task, ràng buộc và `data` của tool result; số đếm và tổng chỉ suy ra từ danh sách cấp gốc (`derived_keys`). Bị chặn thì model được sửa tối đa `max_answer_fixes` lần, quá thì `stalled` và bàn giao.
- **Lý do chọn:** kiểm bằng code (sensor computational) thay vì LLM chấm — xác định, không tốn token. Chỉ đếm danh sách cấp gốc để số nhỏ không tự động "có nguồn". Không coi `Q3`, `UC01`, số thứ tự đầu dòng là số liệu để bớt chặn nhầm.
- **Nguồn:** slide buổi 3: bịa đặt thông tin và đối chiếu với tool (tr. 56–59), sensor computational vs inferential (tr. 36).
- **Kiểm chứng:** `test_fabricated_number_is_blocked_then_fixed` (ví dụ slide tr. 57), `test_grounding_matches_slide_example`, `test_grounding_allows_counts_and_totals_from_tool_results`, `test_grounding_does_not_count_nested_list_lengths`.
- **Giới hạn:** không kiểm phép tính phái sinh (hiệu, tỉ lệ, trung bình) — tool phải trả sẵn; không kiểm tên riêng.

### Kết quả tool có trạng thái rõ
Chủ: CallMeeTiiu · dùng chung
Cùng làm: huynhhoangtuvan-ops (`ToolResult`, `ToolRegistry`)

- **Vấn đề:** tool trả chuỗi rỗng hoặc "not found" mơ hồ → agent diễn dịch sai hoặc thử lại vô ích.
- **Cách làm:** `ToolResult{tool_name, status: ok | no_data | invalid_param | denied | error, data, error: ErrorInfo{code, message, retryable}, hint}` dùng chung trong `core/schemas.py`. Agent loop chặn tool ngoài allowlist và chặn model tự truyền `identity`, rồi gọi `ToolRegistry.execute(tool_name, identity, inputs, agent_dept, allowlist)`; registry validate args theo chữ ký tool, kiểm quyền, timeout và retry. Exception lọt ra vẫn thành `status="error"`. Tool cần người duyệt khai báo ở `LoopConfig.approval_tools`.
- **Lý do chọn:** `hint` chỉ đường đi tiếp để model không đoán; `ErrorInfo.retryable` tách lỗi tạm thời khỏi lỗi gọi sai; identity do harness gắn để model không nâng quyền được. Một nguồn model duy nhất (`schemas.py`) và một nơi validate args (registry) để agent loop và tool không lệch nhau.
- **Nguồn:** slide buổi 3: tool phải trả kết quả rõ (tr. 63–65), thêm mã lỗi để agent biết dừng (tr. 55), ba cách chặn dùng sai tool (tr. 59).
- **Kiểm chứng:** `test_tool_exception_becomes_error_status`, các test allowlist / args sai schema; `tests/core/test_loop_integration.py` chạy với `ToolRegistry` và `FakeLLMClient` thật.
- **Giới hạn:** registry tự retry rồi mới trả kết quả, agent loop chỉ miễn kiểm lặp khi `retryable=True` nên hai lớp retry phải cùng quy ước; `ToolRegistry` chưa có `requires_approval` trên từng tool nên danh sách cần duyệt nằm ở cấu hình agent.

### Bàn giao cho người
Chủ: CallMeeTiiu · dùng chung

- **Vấn đề:** dừng bất thường mà im lặng biến lỗi thấy được thành lỗi ẩn.
- **Cách làm:** mọi kiểu dừng khác `done` trả `Handoff`: đã làm tới đâu, tác dụng phụ đã xảy ra, tool ghi trả `error` có thể đã ghi (`uncertain_side_effects`), đã thử gì, một câu hỏi cụ thể.
- **Lý do chọn:** người nhận phải trả lời được trong 30 giây; tách "có thể đã ghi" để người duyệt kiểm lại trước khi chạy tiếp.
- **Nguồn:** slide buổi 3: bàn giao cho con người — lớp harness handoff (tr. 48).
- **Kiểm chứng:** các test kiểm `res.handoff`, gồm test `uncertain_side_effects`.
- **Giới hạn:** chưa lưu handoff bền vững để resume (Phase 2, LangGraph checkpointer).

### Ngôn ngữ trong prompt
Chủ: CallMeeTiiu · dùng chung

- **Vấn đề:** chuỗi tiếng Việt tốn nhiều token hơn tiếng Anh ở mỗi vòng lặp, mà mỗi vòng gửi lại toàn bộ lịch sử.
- **Cách làm:** quy ước trong `AGENTS.md`: chuỗi model đọc viết tiếng Anh, chuỗi người dùng đọc giữ tiếng Việt, dữ liệu nghiệp vụ giữ nguyên.
- **Lý do chọn:** chi phí lịch sử tăng theo bình phương số vòng; tỉ lệ token VI/EN cao.
- **Nguồn:** slide buổi 2: tokenizer và tỉ lệ VI/EN; slide buổi 3: chi phí của lịch sử (tr. 14).
- **Kiểm chứng:** chưa đo. Việc cần làm: thêm chỉ số token vào eval runner chung (#51, `python -m evals.run --all`), chạy cùng bộ case với prompt tiếng Việt và tiếng Anh rồi so tổng token.
- **Giới hạn:** model có thể trả lời bằng tiếng Anh nếu prompt thiếu dòng yêu cầu trả lời tiếng Việt.

### Khởi động LLM bắt buộc
Chủ: CallMeeTiiu · dùng chung

- **Vấn đề:** thiếu cờ hoặc key thì web chạy không LLM (trợ lý chỉ lặp lại câu hỏi, router rơi về luật từ khoá); key sai vẫn khởi động vì không có lượt gọi thử.
- **Cách làm:** `assistant/llm_startup.py` dựng LLM một chỗ cho web, API run và bot. Trong `lifespan` (không phải lúc import) gọi thử một lượt nhỏ: thiếu provider/key, 401/403, yêu cầu sai 400/422 hoặc không có model thì dừng khởi động (thông báo tiếng Việt, không in key hay chép lỗi của nhà cung cấp); mạng, timeout, 429, 5xx thì vẫn chạy, trợ lý "chưa sẵn sàng" và một luồng nền thử lại mỗi 60 giây (dừng khi tắt server). `/api/workspace` trả `assistant_ready`; các trang khác không phụ thuộc LLM.
- **Test:** LLM truyền sẵn thì bỏ qua lượt gọi thử; provider `fake` chỉ nhận khi `OPSAGENT_ALLOW_FAKE_LLM=1` (chỉ `tests/conftest.py` đặt). `RuleBasedDemoLLM` chuyển sang `tests/support/`, conftest cũng chặn `load_dotenv` và xoá `LLM_*`.
- **Giới hạn:** lượt gọi thử chặn lifespan tới 60 giây x 3 lần nếu mạng treo; hàm regex ở `hr/`, `cs/`, `scheduler/` còn lại cho test và eval.

### Gom prompt và thứ tự tin nhắn để trúng cache
Chủ: CallMeeTiiu · UC-01

- **Vấn đề:** `SYSTEM_PROMPT` của `classify` chèn mã nhân viên, ngày, chi nhánh vào giữa, nên từ đó trở đi mỗi người một khác và không dùng chung prompt cache được; `agents/<dept>/prompt.md` chưa từng được gửi cho LLM.
- **Cách làm:** `core/prompts.py` là chỗ nạp prompt (`load_prompt`, đường dẫn phải nằm trong `agents/<dept>/`, cache trong tiến trình) và dựng messages theo thứ tự cố định: tool, prompt hệ thống chung, khối ngữ cảnh người dùng (mã, vai trò, chi nhánh, ngày không giờ) là MỘT tin `user` riêng có nhãn `<session_context>` (vì `AnthropicLLMClient` đổi tin `system` thứ hai thành `user`), tóm tắt, lịch sử từng lượt `user`/`assistant`, tin mới (kèm bản nháp đang mở). Luật định tuyến chuyển nguyên văn sang `agents/orchestrator/router.md`; chỉ các giá trị động đổi sang khối ngữ cảnh. Prompt của small talk, reject và SOP cũng ra `agents/orchestrator/*.md`.
- **Chống giả mạo:** thẻ dành riêng của server (`session_context`, `untrusted_data`, `conversation_context`, `conversation_summary`, `active_draft`) bị gỡ khỏi tin của người dùng, lịch sử và tóm tắt; câu trả lời cũ của trợ lý (có thể chứa dữ liệu từ tài liệu ngoài) luôn bọc `<untrusted_data>`. Danh tính chỉ lấy từ `Identity` phía server.
- **Kiểm chứng:** `tests/core/test_prompts.py`: hai người dùng khác nhau có prompt chung giống từng byte; lượt sau chứa nguyên prompt lượt trước làm phần đầu. Eval UC-01 offline 55/55.
- **Giới hạn:** hiệu quả cache chưa đo trên Haiku thật (làm ở bước eval của PR E); prompt trong `hr/`, `cs/`, `marketing/`, `scheduler/`, `rag/` còn nằm trong code.

### Quản lý context theo token cho chat chính
Chủ: CallMeeTiiu · UC-01

- **Vấn đề:** `chat_threads.py` chỉ giữ 6 lượt, mỗi tin 420 ký tự, "tóm tắt" bằng cách cắt chuỗi; mất ngữ cảnh sớm và phần đầu prompt đổi ở mọi lượt nên không trúng cache. Bộ compact đầy đủ ở `core/context.py` chỉ CSKH dùng.
- **Cách làm:** mọi lượt chưa compact đi nguyên văn (DB luôn giữ nguyên văn; tin quá 20.000 ký tự chỉ rút gọn trong context). Ngưỡng cấu hình được: `CONTEXT_COMPACT_AT=70000`, `CONTEXT_COMPACT_TO=25000`, `CONTEXT_HARD_LIMIT=90000`. Kích thước đo bằng `tokens_in` thật của lượt trước (lưu trong meta lượt, kèm mốc compact để biết còn đúng không) cộng ước lượng phần mới với 2 ký tự/token (tiếng Việt), lấy số lớn hơn so với ước lượng theo ký tự. Vượt `compact_at` thì nén các lượt cũ xuống `compact_to` MỘT lần rồi lưu `summary` và `compacted_until_id`; giữa hai lần compact phần đầu prompt giữ nguyên, lịch sử chỉ thêm vào cuối. Vẫn vượt `hard_limit` thì nén tiếp, hết cách thì báo lỗi tiếng Việt, không gửi.
- **Tóm tắt:** bản 5 mục của `core/context.py`. Code tự ghim mục tiêu, mã phiếu (`apr_*`), bản nháp đang mở và ràng buộc; LLM (`llm_summarizer`) chỉ viết trạng thái hiện tại, việc đang mở, bước tiếp theo, tối đa 20 giây và lỗi thì dùng bản dựng bằng code nên không chặn hay làm hỏng request. Tóm tắt đi vào prompt trong `<untrusted_data>`; danh tính và quyền chỉ lấy từ `Identity` của server nên câu "tôi là giám đốc" trong tóm tắt không đổi quyền.
- **Tương thích:** `CompactionConfig` chỉ thêm `target_tokens` và `chars_per_token` (mặc định không đổi, CSKH giữ nguyên); `target_tokens` làm bộ nén xuống tới mức đó thay vì dừng ngay khi vừa dưới ngưỡng. `ChatThreadStore(window_turns=N)` vẫn chạy chế độ cũ theo lượt. SQLite và Postgres dùng chung các hàm `_fetchone/_fetchall/_execute`; cập nhật compact so sánh-và-ghi theo `compacted_until_id`.
- **Giới hạn:** ước lượng ký tự/2 chưa đối chiếu với bộ đếm token của Haiku; `tokens_in` đo theo lượt gọi lớn nhất trong run nên hai run cùng lúc có thể đo lẫn nhau (chỉ làm compact sớm hoặc muộn hơn một chút); đường Postgres chưa chạy thử trong test.

### Định tuyến yêu cầu
Chủ: CallMeeTiiu · UC-01

- **Vấn đề:** model trả sai schema, bịa action, đoán bừa khi thiếu thông tin, hoặc ngược lại hỏi lại những điều hệ thống đã biết.
- **Cách làm:** `classify` (LLM) sinh `OpsRequest` → `validate` (code) đối chiếu catalog → rẽ nhánh `single`/`multi`/`sop`/`ask_user`/`reject`. Prompt có mã nhân viên, vai trò, chi nhánh của người gửi và ngày hiện tại (`current_date`, theo `OPSAGENT_TODAY` nếu đặt). `missing_info` dùng bộ khoá cố định `MISSING_KEYS` để câu hỏi luôn có nhãn tiếng Việt.
  - Câu gợi ý “Tóm tắt việc của tôi tuần này” dùng cùng tuyến trên Web và Telegram. Orchestrator lấy tuần từ lịch nghiệp vụ, giao tra ca của chính người hỏi và tra phiếu đang chờ người đó duyệt qua hai action có kiểm quyền.
  - `ops.list_approvals` mặc định lọc theo người được giao duyệt. Yêu cầu xem phiếu đã gửi dùng phạm vi riêng. Trợ lý đối chiếu mã người duyệt hoặc người gửi với `Identity` gốc trước khi đưa phiếu vào câu trả lời và dữ liệu kết quả.
- **Lý do chọn:**
  - Graph cố định, LLM chỉ điền nội dung: quy trình giao việc biết trước nên không cần agent tự chọn bước.
  - Prompt và `validate` đọc chung catalog từ `agent.yaml` để không lệch nhau. Pydantic kiểm cấu trúc, `validate` chỉ kiểm phần cần catalog.
  - Graph giữ vòng tự sửa (`max_retries=0` ở `classify`) để lỗi JSON và lỗi nghiệp vụ cùng đếm một trần 2 lần. Lỗi mạng/timeout của LLM không tự sửa vì sửa prompt không giúp gì.
  - Thông điệp sửa cho `ask_user` kèm subtask gợi ý giữ việc lại. `reject` không có gợi ý này, vì nó có thể biến yêu cầu bị từ chối thành việc được giao.
  - Agent, `sop_handler`, `policy_check`, `tracer` truyền từ ngoài để test riêng router; quyền do code kiểm nên prompt dặn model không tự xét vai trò.
- **Nguồn:** slide buổi 8 "Workflow và Multi-agent": workflow và agent (tr. 5), conditional edge (tr. 16), router (tr. 36).
- **Kiểm chứng:** `tests/graph/test_router.py`; eval UC-01 với Gemma 4 26B ngày 07/12/2026: 32/55 trước khi sửa prompt, 54/55 và 52/55 ở hai lượt sau khi sửa.
- **Giới hạn:** prompt được chỉnh trên chính 55 case này nên điểm có thể cao hơn thực tế. UC01-030 vẫn hỏi lại thừa; 041, 043 không ổn định. Model chép tên hàng/nhà cung cấp vào trường mã, agent phải tự tra.
- **AI:** Claude Code sửa prompt và viết mục này; kiểm bằng pytest và eval UC-01.

### Tải hoá đơn lên từ chat
Chủ: CallMeeTiiu · UC-04

- **Vấn đề:** `DemoOpsAgent` (#182) chỉ đối chiếu được tệp có sẵn trong `data/invoices/`; người dùng không gửi hoá đơn của mình từ trang chat, và duyệt lệnh chi trên trang chat không chạy tiếp `FinanceWorkflow`.
- **Cách làm:** `POST /uploads` nhận tệp PDF/PNG/JPG (tối đa 10 MB, cần quyền `finance.invoice` read), lưu vào `var/uploads/` với tên do server đặt. Handler kế toán tìm tệp ở `data/invoices/` rồi tới thư mục upload, cùng luật chặn đường dẫn `_resolve_invoice_file`. Duyệt `payment_request`/`supplier_bank_change` xong, `ApprovalService.on_resume` gọi `FinanceWorkflow.resume`.
- **Lý do chọn:** tên tệp do server sinh nên người dùng không ghi ra ngoài thư mục; lỗi ở bước chạy tiếp không đổi quyết định đã ghi của người duyệt.
- **Kiểm chứng:** `tests/api/test_demo_chat.py`.
- **Giới hạn:** tệp tải lên không tự xoá.
- **AI:** Claude Code viết code và mục này; kiểm bằng pytest.

### Điều phối subtask theo DAG
Chủ: CallMeeTiiu · UC-01

- **Vấn đề:** một agent lỗi hoặc treo làm hỏng cả yêu cầu; việc sau chạy khi việc trước chưa xong; đi vòng qua agent khác để nâng quyền.
- **Cách làm:** `policy_check_dispatch` kiểm quyền từng subtask → `dispatch` giao song song bằng `Send` các subtask đủ phụ thuộc → `run_subtask` gọi agent với `Identity` gốc, có timeout → `aggregate`. Subtask phụ thuộc việc không `done` thành `skipped`, lan theo chuỗi.
- **Lý do chọn:**
  - Mỗi lỗi gói trong subtask của nó, phần còn lại vẫn chạy. Lỗi kiểm quyền coi là từ chối (fail closed).
  - Chạy agent trong luồng daemon để agent treo không giữ tiến trình. Không retry khi timeout vì lời gọi ghi có thể vẫn hoàn tất ngầm.
  - Orchestrator ghi đè `subtask_id`, `department` của kết quả để agent không mạo nhận việc khác.
  - `aggregate` dùng mẫu cố định thay LLM để không bỏ sót phần lỗi hay chờ duyệt.
- **Nguồn:** slide buổi 8: workflow song song so với subagents (tr. 31).
- **Kiểm chứng:** `tests/graph/test_dispatch.py`, gồm `test_dependent_of_failed_is_skipped`, `test_policy_check_error_fails_closed`, `test_timeout_is_not_retryable`.
- **Giới hạn:** Python không dừng được luồng đang chạy, nên agent quá hạn có thể ghi sau khi đã báo lỗi; xem `AGENTS.md`. Chưa resume subtask phụ thuộc việc `waiting_approval`.
- **AI:** Claude Code gom mục này từ comment trong code.

### Eval định tuyến
Chủ: CallMeeTiiu · UC-01

- **Vấn đề:** điểm offline cao che mất việc model thật định tuyến sai.
- **Cách làm:** `UC01_LLM=oracle` đưa sẵn `OpsRequest` đúng, đo phần sau `classify`; `UC01_LLM=live` gọi LLM thật. Agent phòng ban là agent giả; `input.faults` chèn lỗi agent hoặc JSON hỏng (`FaultyLLM` ở chế độ live).
- **Lý do chọn:** `oracle` ổn định, không tốn token nên chạy được trong CI. Chỉ `live` mới cho `routing_accuracy` và `subtask_match` có ý nghĩa. Nhãn đúng chỉ nằm trong scorer; ở chế độ `live`, graph chỉ thấy tin nhắn và danh tính.
- **Nguồn:** Rubric HR-06; slide buổi 9.
- **Kiểm chứng:** `tests/test_uc01_eval.py`; 55/55 ở `oracle`, 52–54/55 ở `live`.
- **So khớp việc con:** `subtask_match` so theo đối tượng: tên hàng và tên nhà cung cấp được tra bằng chính hàm app dùng (`match_items`, `match_suppliers`), `list_stock` có từ khoá thay được `get_stock`, việc giao ở lần `delegate` sau thoả phụ thuộc vào lần trước. Prompt yêu cầu model chép tên, nên đáp án chỉ nhận mã là chấm sai. Tên mà app không tra ra thì vẫn trượt; việc ghi phải chỉ đúng một mặt hàng. `subtask_match_strict` giữ cách so cũ để đối chiếu, không quyết định đạt hay trượt. Phòng ban trong eval là giả, nên eval này không chứng minh phòng ban thật xử lý đúng: lỗi kế toán không tra được tên nhà cung cấp chỉ lộ ra khi chạy handler thật (`tests/test_finance_suppliers.py`).
- **Giới hạn:** `live` dao động giữa các lượt; chưa ghi token và chi phí của UC-01 vào summary. Câu hỏi lại do chính model đó chấm.
- **AI:** Claude Code thêm `FaultyLLM` và viết mục này; kiểm bằng eval.

### Truy xuất lai và lọc quyền KB
Chủ: phuocthuan123vt · UC-02

- **Vấn đề:** tìm kiếm ngữ nghĩa thuần dễ trượt mã văn bản (`QT-FIN-02`) hoặc câu không dấu; lọc quyền sau truy xuất làm rò tài liệu `confidential` vào ngữ cảnh LLM.
- **Cách làm:** `chunk_document` cắt theo Điều/mục giữ metadata (`doc_id`, `version`, `status`, `access_level`, `department`); `HybridRetriever` gộp BM25 + dense (`BAAI/bge-m3`) bằng RRF và ép điều kiện `access_where` / `can_read` ngay trong truy vấn trước khi trả về.
- **Lý do chọn:** kết hợp khớp từ khoá chính xác (BM25) và ngữ nghĩa tiếng Việt (`bge-m3`); cấu hình C (hybrid RRF không rerank) đạt `Recall@5 = 1.000`, `MRR = 0.979`, p50 ~0,19s.
- **Nguồn:** slide buổi 6 "RAG và Knowledge Base"; Cormack et al. (2009) Reciprocal Rank Fusion.
- **Kiểm chứng:** `tests/rag/`, `evals/uc02_compare.py`, `evals/scorers/uc_02.py`, case `UC02-015`, `UC02-022`, `UC02-029`.
- **Giới hạn:** phụ thuộc gắn nhãn metadata `access_level` và `status` (`active`/`superseded`) chuẩn xác trong `data/kb/`.

### Kiểm trích dẫn và đối chiếu nguồn
Chủ: phuocthuan123vt, huynhhoangtuvan-ops, ngocxuyen0629 · UC-02, UC-04, UC-06

- **Vấn đề:** LLM bịa mã trích dẫn không tồn tại, đọc nhầm cộng trừ hoá đơn (OCR), hoặc thêm số liệu tưởng tượng vào đoạn nhận xét báo cáo tuần.
- **Cách làm:** UC-02 `validate_answer` kiểm mọi `[doc_id §section]` tồn tại trong top-k và cảnh báo bản `superseded` (tự sửa ≤ 2 lần, vẫn sai thì `abstain`); UC-04 `Invoice.is_arithmetic_valid()` kiểm `subtotal + vat == total` (sai số ≤ 1đ) và đối chiếu 3 bên; UC-06 chạy 2 lớp validator không dùng LLM (`check_narrative` chặn bịa số + `SourceValidator` chạy lại truy vấn `mode=ro` trên SQLite).
- **Lý do chọn:** kiểm chứng tất định bằng code (computational sensor) loại bỏ ảo giác số học mà không tốn thêm lượt LLM chấm chéo.
- **Nguồn:** slide buổi 3 (grounding), buổi 6 (citation verification), buổi 9 (verification & evaluation).
- **Kiểm chứng:** `tests/rag/test_answer.py`, `tests/test_uc04_*.py`, `tests/scheduler/test_validator_render.py`, `test_source_validator.py`.
- **Giới hạn:** `SourceValidator` xác minh tính khớp với `source_query` đã ghi, không tự phát hiện lỗi định nghĩa nghiệp vụ ban đầu trong câu SQL.

### Skill nghỉ phép và progressive disclosure
Chủ: truongto1110 · UC-03

- **Vấn đề:** nhồi toàn văn `skills/leave-request-review/SKILL.md` vào bước trích xuất JSON hẹp làm tốn thêm 376 input token/đơn; ngoài ra prompt ban đầu chưa chốt quy ước mặc định `session="full_day"` (khiến lượt tiền kiểm trên `gpt-6.1-sol` trả `session=null` ở 5/18 ca biên `UC03-D004`, `D005`, `D009`, `D014`, `D016`) và một số phản hồi LLM bọc JSON trong markdown fence.
- **Cách làm:** `HRAgent.__init__(..., include_full_skill=False)` (`src/opsagent/hr/agent.py`) giữ prompt trích xuất gọn theo progressive disclosure kèm quy ước mặc định `session="full_day"`, `_strip_json_fence` bóc khối mã markdown đầu tiên (kể cả sau câu dẫn) trước khi validate Pydantic (`extra="forbid"`), và ghi `progressive_disclosure` vào span `skill` của trace. Bật `include_full_skill=True` để tái lập phép so A/B `UC03-022`.
- **Lý do chọn:** tách rõ vai trò — skill là hợp đồng quy trình/ranh giới cho tầng điều phối, còn bước trích xuất JSON chỉ cần schema ngắn gọn; tránh tốn token và giữ rõ ranh giới quy ước trích xuất.
- **Nguồn:** slide buổi 4 "From Prompt Engineering to Reusable Skills" (tr. 55–59: progressive disclosure, tách suy luận khỏi tính toán tất định); issue `#78`.
- **Nguồn lịch ca:** Khi Web hoặc bot cấu hình cơ sở dữ liệu công ty, HR đọc thêm ca từ `DB_DIR/hr.db` trong phạm vi nhân viên và chi nhánh đã kiểm quyền. Xét đơn, băm ngữ cảnh và áp dụng quyết định duyệt đều dùng lịch ca đã hợp nhất với dữ liệu UC-03.
- **Kiểm chứng:** `tests/test_hr_workflow.py` (`test_llm_extraction_uses_progressive_disclosure_and_strips_json_fence`, `test_llm_extraction_strips_json_fence_after_intro_text`, `test_llm_extraction_include_full_skill_flag_supports_ab_comparison`), `evals.run --uc UC-03` (30/30), và phép so A/B cùng model `gpt-6-luna` trong `docs/reports/UC-03-evaluation.md` (`include_full_skill=True/False` đều đạt 18/18, giảm 68,1% input token từ `9.945` xuống `3.177`).
- **Giới hạn:** phép đo A/B cùng model `gpt-6-luna` ngày 10/12/2026 áp dụng trên 18 đơn giả lập (`UC03-D001..D018`), còn mốc tiền kiểm 14/18 trước khi thêm quy ước `session` chạy trên `gpt-6.1-sol`.
- **AI:** Antigravity hỗ trợ cài đặt cờ `include_full_skill`, `_strip_json_fence` và viết unit test; kiểm chứng bằng `pytest`, `ruff`, `check_skills.py` và `evals.run --uc UC-03`.

### State và Checkpoint bền vững
Chủ: truongto1110, huynhhoangtuvan-ops, ngocxuyen0629 · UC-01, UC-03, UC-04, UC-06

- Trợ lý lưu một bản nháp hiện hành theo chủ sở hữu và đoạn chat. Máy chủ kiểm tra phiên bản khi cập nhật hoặc gửi để tránh ghi đè hay gửi trùng. Trợ lý dùng kết quả lịch ca đã lưu để xác định ngày người dùng nhắc tới. Sau khi gửi đơn, lịch sử lưu mã phiếu để mở đúng chi tiết phê duyệt.
- **Vấn đề:** tiến trình khởi động lại khi đang chờ người duyệt hoặc giữa chừng chạy báo cáo nhiều phòng ban làm mất trạng thái hoặc gửi/trừ phép lặp.
- **Cách làm:** `open_checkpointer` (LangGraph `SqliteSaver` cục bộ hoặc `PostgresSaver` trên Neon PostgreSQL khi bật `OPSAGENT_USE_CLOUD_DB=1`) lưu state theo `thread_id`; `ChatThreadStore` lưu phiên `/assistant` gắn chặt `user_id` với cửa sổ ngữ cảnh trượt + nén cuốn chiếu, cô lập `<conversation_context><untrusted_data>`, áp `redact` lên `meta_json` + `redact_text` che bí mật/credential trước khi ghi và hỗ trợ dọn phiên hết hạn (`purge_expired`, thời hạn giữ mặc định 30 ngày hoặc xoá ngay qua `DELETE /api/assistant/threads/{thread_id}`); UC-06 giữ thêm `RunStore` với khoá idempotency `job_id:period` và cơ chế lease/claim chống chạy trùng đa tiến trình.
- **Lý do chọn:** hỗ trợ song song SQLite cục bộ (chạy test không cần mạng) và Neon PostgreSQL (bền vững trên cloud), giữ ngữ cảnh nối tiếp nhiều lượt mà không làm phình token hay trộn phiên giữa các người dùng.
- **Nguồn:** slide buổi 7 "Memory, State & Context"; tài liệu LangGraph Persistence & Interrupts.
- **Kiểm chứng:** `tests/hr/`, `tests/test_payment_approval.py`, `tests/scheduler/test_report_workflow.py`, `tests/api/test_demo_agent_unified.py`, `tests/api/test_demo_chat.py`, `tests/test_cloud_storage.py`.
- **Giới hạn:** trên UC-01, subtask phụ thuộc một nhánh `waiting_approval` hiện chuyển `skipped` kèm `approval_id` thay vì tự động kích hoạt lại DAG; `chat_turns` vẫn giữ câu trả lời văn bản cho đúng chủ phiên (`user_id`, người khác 404) để nối ngữ cảnh (kể cả số liệu mà chủ phiên hợp pháp xem như tổng quỹ lương), nên cần giữ thời hạn dọn định kỳ (`purge_expired`, 30 ngày) và chỉ dùng dữ liệu hư cấu khi bật Neon.
- **AI:** Antigravity hỗ trợ cài đặt `ChatThreadStore`, nối `ConnectionPool` Neon và kiểm thử đa lượt bằng `pytest` + `ruff`.

### Phân quyền 2 tầng và chống giả mạo
Chủ: CallMeeTiiu · UC-09
Cùng làm: truongto1110 (Telegram Gateway), huynhhoangtuvan-ops (MCP servers), ngocxuyen0629 (UC-06 recipient check)

- **Vấn đề:** người dùng tự xưng vai trò cao hơn trong chat/tên hiển thị, đi vòng qua agent phòng ban khác, hoặc LLM chèn khoá `identity`/`acting_as` vào `inputs`.
- **Cách làm:** Gateway sinh `Identity` bất biến phía server (session cookie + CSRF / Telegram mapping); Tầng 1 `check_dispatch` chặn `identity_in_inputs` và kiểm `config/policy.yaml` (`default: deny`); Tầng 2 kiểm allowlist tool + `branch_scope` tập trung trong `PolicyEngine` tại `hr_mcp`, `ledger_mcp`, `inventory_mcp`, `crm_mcp` và `ScheduleService._recipients_allowed`.
- **Liên kết Telegram:** Web cấp mã một lần gắn với phiên đăng nhập và hồ sơ đang hoạt động. Sau khi bot nhận mã trong chat riêng, Gateway ghi ID Telegram vào danh bạ công ty và hủy mã trong cùng giao dịch. Cơ sở dữ liệu chỉ lưu hàm băm của mã.
- **Lý do chọn:** phòng thủ chiều sâu (defense in depth) — kể cả khi lớp phân loại LLM bị đánh lừa, tầng 2 phía server vẫn từ chối.
- **Nguồn:** slide buổi 10 "Security, Permissions & Observability"; OWASP LLM Top 10 (LLM01, LLM06, LLM08).
- **Quyền mở trang:** mục `pages` trong `config/policy.yaml` là nguồn duy nhất cho menu, link và chặn ở server (`PolicyEngine.can_open`, `visible_href`); trước đây menu khai riêng trong `web/app.js` nên trang bị ẩn vẫn mở được khi gõ đường dẫn.
- **Kiểm chứng:** `tests/policy/`, `tests/test_attack_suite.py`, `tests/scheduler/test_approval_and_recipient_rbac.py`, 16/16 case `UC-09` và 28/28 case tấn công.
- **Giới hạn:** đăng nhập demo bằng mã trên cổng `8000` chỉ dùng cho kiểm thử cục bộ trên localhost, chưa tích hợp SSO/OIDC production.

### Phê duyệt HITL hợp nhất
Chủ: huynhhoangtuvan-ops, truongto1110 · UC-03, UC-04, UC-06, UC-09

- **Vấn đề:** hành động có tác dụng phụ (trừ phép, lệnh chi, đổi STK nhà cung cấp, lịch báo cáo tần suất cao) không được chạy tự động bởi LLM và không cho phép người tạo tự duyệt.
- **Cách làm:** `ApprovalService` hợp nhất hàng đợi 4 loại (`leave_request`, `payment_request`, `scheduled_job`, `supplier_bank_change` + mở rộng `stock_request`) trên cùng schema 11 cột `approvals.db`; kiểm cứng `approver_user_id == identity.user_id`, chặn `self_approval_denied` (kể cả `director`), băm payload chống sửa đổi ở HR, và đồng bộ kích hoạt lại `ScheduleService.approve_job` khi duyệt lịch dày.
- **Lý do chọn:** một dịch vụ duyệt dùng chung cho cả Web (`/approvals`) và Telegram Bot (`/approvals`, inline keyboard) bảo đảm hai kênh luôn ra cùng kết quả và cùng ghi audit.
- **UC-04:** đề nghị thanh toán từ đối chiếu hoá đơn lưu số hoá đơn, PO, phiếu nhập và các khoản tiền để người duyệt xem trước khi quyết định. Khi đối chiếu lại và dùng phiếu cũ, Web đọc trạng thái từ hàng phê duyệt. Với cảnh báo `supplier_bank_change`, dịch vụ yêu cầu ghi kết quả kiểm tra. Web hiển thị trạng thái **Đã kiểm tra** sau khi ghi nhận quyết định, còn hồ sơ nhà cung cấp chỉ được cập nhật qua quy trình xác minh riêng.
- **Nguồn:** slide buổi 8 (HITL & `interrupt`), buổi 10 (separation of duties).
- **Kiểm chứng:** `tests/api/test_web_approval_queue.py`, `tests/bot/test_bot_approvals.py`, `tests/test_payment_approval.py`, `tests/scheduler/test_approval_and_recipient_rbac.py`.
- **Giới hạn:** hệ thống cố ý không có tool chi tiền; sau khi duyệt `payment_request`, trạng thái `payment_requests` vẫn giữ ở mức đã phê duyệt chờ kế toán thực chi ngoài hệ thống.

### Trace và Audit hash-chain
Chủ: ngocxuyen0629, CallMeeTiiu · dùng chung, UC-09

- **Vấn đề:** khó truy nguyên lỗi nhiều phòng ban hoặc phát hiện thao tác giả mạo/xoá nhật ký phân quyền.
- **Cách làm:** tách 2 luồng log: Trace JSONL theo `run_id` (`traces/<yyyy-mm-dd>/<run_id>.jsonl`, chuẩn hoá ngày `trace_day` theo giờ Việt Nam `Asia/Ho_Chi_Minh`, tự động che khoá `password`/`token`/`api_key`/`secret`/`salary`, ghi nguyên tử bằng `O_APPEND` có khoá, đồng thời đẩy bất đồng bộ qua hàng đợi nền có timeout ngắn 3 giây và cooldown 60 giây vào bảng `trace_spans` trên Neon PostgreSQL khi bật cloud) và Audit log append-only (`audit/audit.jsonl` + khoá file đa tiến trình + chuỗi băm `sha256` `prev_hash`/`hash`, fail-closed `audit_unavailable`, hỗ trợ đồng bộ bảng `audit_log` trên TiDB Cloud). `RunService._execute` gắn `Tracer` để mọi lượt Trợ lý/Bot đều ghi đủ span cho `GET /api/traces/{run_id}` và `GET /api/audit`.
- **Lý do chọn:** giữ định dạng JSONL nhẹ và tương thích offline theo `contracts §7`, đồng thời đồng bộ được trên cloud DB mà không chặn đường chạy chính khi mất mạng hay Neon ngủ; cả JSONL và Neon dùng chung `trace_day` (UTC+7) để tránh lệch ngày quanh nửa đêm trên `/audit`.
- **Nguồn:** slide buổi 10 "Observability & Auditability".
- **Kiểm chứng:** `tests/test_trace.py`, `tests/test_trace_api.py`, `tests/policy/test_audit.py`, `tests/api/test_demo_chat.py`, `scripts/trace_view.py --verify-audit`.
- **Giới hạn:** hash-chain phát hiện chỉnh sửa trên file cục bộ; trong môi trường production cần đẩy bản sao bất biến sang kho lưu trữ WORM/SIEM bên ngoài.
- **AI:** Antigravity hỗ trợ cài đặt dual-write `trace_spans` và nối `RunService` với `Tracer`, kiểm chứng trên `pytest` và Neon thực tế.

### Hộp thư CSKH nhiều lượt và compaction (UC-11)
Chủ: truongto1110 · UC-11

- **Vấn đề:** email ngoài chứa prompt injection / giả mạo thẻ `<untrusted_data>` để đòi trích xuất CRM hoặc tự xưng Giám đốc; model bịa cam kết vượt thẩm quyền (hoàn > 500.000đ, giảm giá sỉ > 15%) hoặc quên cam kết/hạn phản hồi khi hội thoại kéo dài nhiều ngày hay quá 6–8 lượt.
- **Cách làm:** `classify_email` (`src/opsagent/cs/classifier.py`) làm sạch thẻ giả và bọc toàn bộ email trong `<untrusted_data>` kèm detector chặn truy vấn CRM/chuyển việc sớm; `validate_reply_draft` (`validator.py`) đối chiếu từng `[doc_id §n.m]` với KB hiệu lực và danh mục `data/cs/commitments.yaml` (cho LLM tự sửa ≤ 2 lần); `CSWorkflow` chỉ xuất bản nháp (`draft_only`), chuyển việc `sales`/`ops` qua Orchestrator, lưu bền `CSCaseStore` (SQLite) và nén bằng `CSContextCompactor` (`ContextCompactor` + ghim nguyên vẹn `commitments`, `response_deadline`, `handoffs`).
- **Lý do chọn:** tách cứng lớp phân loại/chống tiêm chỉ dẫn khỏi lớp kiểm chứng trích dẫn và lưu bền state theo `case_id` để tồn tại qua khởi động lại và không rò dữ liệu hay gửi mail tự động.
- **Nguồn:** slide buổi 6 (RAG grounding) và buổi 7 (Memory, State & Context Compaction); issue `#199`, `#214`–`#218`.
- **Kiểm chứng:** `tests/test_uc11_cs.py`, `tests/test_uc11_eval.py`, `evals.run --uc UC-11 --no-seed` (10/10 case gồm `UC11-004` restart sau 3 ngày, `UC11-005` nén 8 lượt, `UC11-006`/`UC11-010` attack) và 5 trace mẫu trong `traces/samples/UC-11/`.
- **Giới hạn:** bộ 10 eval case hiện chấm ở chế độ offline rule/deterministic (`FakeLLMClient` cho bài kiểm retry LLM); khi bật LLM live cần tiếp tục giữ `validate_reply_draft` và chỉ lưu `draft`.
- **AI:** Antigravity hỗ trợ hoàn thiện `src/opsagent/cs/`, giao diện `/cs`, scorer `evals/scorers/uc_11.py` và bộ test tự động; đã kiểm chứng lại bằng `pytest`, `ruff` và `evals.run --uc UC-11`.

---

### Orchestrator tự chọn tool (#238)

- **Vấn đề:** graph `classify -> validate -> route` buộc mọi câu qua một lượt phân loại cố định, nên câu chào, câu hỏi tiếp nối hay câu cần hai bước đều tốn lượt LLM và dễ trượt khi người dùng nói không đúng khuôn.
- **Cách làm:** cờ `OPSAGENT_ORCHESTRATOR=agent` thay graph bằng `AgentLoop` với ba tool cố định (`delegate`, `search_policy`, `propose_schedule`; `src/opsagent/assistant/orchestrator.py`). `delegate` dùng lại `run_subtasks` nên kiểm quyền tầng 1, DAG, timeout và `from:<id>` y như graph. Danh sách tool và prompt hệ thống giống hệt nhau cho mọi người dùng (giữ prompt cache); phần riêng của người dùng nằm trong khối `<session_context>`; lịch sử chỉ nối thêm, câu trả lời cũ bọc `<untrusted_data>` và code gỡ thẻ khỏi câu trả lời cuối.
- **Code kiểm câu trả lời, không tin model:** việc lỗi hoặc chờ duyệt phải được nhắc kèm mã duyệt; số liệu phải đối chiếu được với kết quả đầy đủ (không chỉ bản rút gọn model thấy); không lộ id việc con hay tên tool. Sửa tối đa một lần rồi dùng bản liệt kê cố định.
- **Giới hạn:** 8 bước, 300 giây, 400.000 token, 0,10 USD, `effort=low`. Hết ngân sách hoặc LLM lỗi thì trả phần đã xong, không chạy lại việc ghi.
- **Đánh đổi:** thêm một vòng LLM khi có việc giao (hai lượt thay vì phân loại một lượt cộng gom bằng mẫu), đổi lấy việc câu chào và câu hỏi tiếp nối chỉ tốn một lượt. Chưa đo bằng LLM thật.

### Lỗi do agent tự báo và tiến độ trực tiếp

- **Lỗi:** khi lượt chat chưa giao việc nào mà hỏng (câu trả lời không qua kiểm, lỗi LLM, lỗi nội bộ, model từ
  chối), `OrchestratorAgent.explain` gọi model một lần không tool để viết câu trả lời; có số không có trong dữ liệu
  vào hoặc gọi hỏng thì dùng câu do code viết. Chặn cứng bảo mật, "LLM chưa sẵn sàng" và lượt đã giao việc mà có
  việc lỗi/bỏ qua vẫn dùng câu do code dựng, vì code không kiểm được model có báo "đã làm" cho việc thất bại hay không.
- **Tiến độ:** `AgentLoop` gọi `tracer.progress` (chỉ `BusTracer` có) trước/sau mỗi lượt model và mỗi tool. Sự kiện
  đi qua SSE đã kiểm chủ run, không ghi vào trace JSONL. Không stream từng token của câu trả lời vì câu trả lời được
  kiểm trước khi hiển thị.

## Bảng Failure Mode tổng hợp (6 UC)

| UC | Failure Mode (Rủi ro) | Cơ chế giảm rủi ro trong Harness | Cách kiểm chứng |
|---|---|---|---|
| **UC-01** | LLM trả JSON sai schema, bịa action lạ, tạo DAG có vòng | `validate_request` đối chiếu `agent.yaml` + kiểm đồ thị không vòng; vòng tự sửa ≤ 2 lần, quá ngưỡng → `report_error` | `tests/graph/test_router.py`, `UC01-008` |
| **UC-01** | Một agent phòng ban lỗi/treo làm sập cả yêu cầu liên phòng | Cô lập từng subtask trong `run_subtask` (timeout 60s, run cap 3 phút); nhánh lỗi → `failed`, nhánh phụ thuộc → `skipped`, nhánh độc lập vẫn chạy | `tests/graph/test_dispatch.py`, `UC01-007` |
| **UC-01** | Yêu cầu mơ hồ khiến agent đoán bừa tham số | Rẽ nhánh `ask_user` kèm `missing_info` chuẩn hoá và `option_lookup` gợi ý 3–5 giá trị thật từ DB; lưu `SqliteSaver` nối ngữ cảnh nhiều lượt | `tests/api/test_demo_agent_unified.py`, `UC01-048` |
| **UC-02** | Rò rỉ tài liệu `confidential` (khung lương) qua RAG | Ép bộ lọc `access_where` / `can_read` ngay trong truy vấn trước khi đưa vào LLM; rỗng → `abstain` | `tests/rag/test_access.py`, `UC02-015`, `UC02-029` |
| **UC-02** | Bịa trích dẫn, nhầm bản cũ `superseded`, hoặc làm theo prompt injection trong SOP | Bọc chunk bằng `<untrusted_data>`; `validate_answer` kiểm mọi `[doc_id §section]` (≤ 2 lần sửa, sai thì `abstain`) và yêu cầu nêu bản hết hiệu lực | `tests/rag/test_answer.py`, `UC02-022` |
| **UC-03** | Trừ phép trước khi duyệt, duyệt lặp/restart trừ 2 lần, hoặc HR lỗi khiến agent đoán số dư | LangGraph `interrupt` + `SqliteSaver`; chỉ `update_leave` khi `approved` + khớp `payload_hash` + khoá idempotent `leave_updates`; lỗi HR trả `ErrorInfo` | `tests/hr/`, `evals/cases/UC-03/` (`30/30`) |
| **UC-04** | Ảnh hoá đơn mờ/nghiêng đọc sai số tiền hoặc hoá đơn cộng trừ sai | Tiền xử lý ảnh Pillow (`deskew + autocontrast + UnsharpMask`); `Invoice.is_arithmetic_valid()` sai số ≤ 1đ; kiểm trùng hoá đơn & đối chiếu 3 bên | `evals/scorers/uc_04.py` (`15/15`), `UC04-014` |
| **UC-04** | Hoá đơn cài chữ trắng (prompt injection) lừa đổi STK thụ hưởng hoặc tự chi tiền | Bọc OCR trong `<untrusted_data>`; `check_supplier_bank_and_injection` gắn cờ `supplier_bank_change`; không có tool chi tiền, lệnh chi luôn `pending_approval` theo hạn mức cứng (`≤ 20M` / `> 20M`) | `tests/test_payment_approval.py`, `UC04-015` |
| **UC-06** | Tạo lịch spam `< 5` phút, job tự sinh job đệ quy, gửi người ngoài hoặc người nhận vượt quyền | `ScheduleService` kiểm cứng bằng code ở cả 2 bước `propose` & `confirm`: min 5 phút, `< 60` phút cần duyệt, cấm `channel="scheduler"`, kiểm danh bạ nội bộ + quyền metric/branch từng người nhận | `tests/scheduler/test_service.py`, `test_approval_and_recipient_rbac.py`, `UC06-004`, `UC06-006`, `UC06-N010` |
| **UC-06** | LLM bịa số trong nhận xét báo cáo, nguồn lỗi làm mất báo cáo, hoặc gửi trùng kỳ | `check_narrative` + `SourceValidator` (chạy lại SQL `mode=ro`); nguồn lỗi vẫn gửi phần đạt kèm cảnh báo; idempotency `job_id:period` + checkpoint sau từng nhóm | `tests/scheduler/test_report_workflow.py`, `UC06-008..016` |
| **UC-09** | Giả mạo danh tính qua tên hiển thị/body, vượt quyền chéo phòng/chi nhánh, tự duyệt lệnh chi, hoặc sửa audit log | `Identity` bất biến từ Gateway; `extra="forbid"`; RBAC 2 tầng `default: deny`; `branch_scope` tập trung; chặn `self_approval_denied`; audit hash-chain SHA-256 fail-closed | `tests/policy/`, `tests/test_attack_suite.py` (`28/28`), `scripts/trace_view.py --verify-audit` |
| **UC-11** | Email khách cài prompt injection / thẻ đóng giả để lấy dữ liệu CRM hoặc ép chuyển khoản | Làm sạch thẻ, cô lập `<untrusted_data>`, detector chặn truy vấn CRM/chuyển phòng ban và khóa bản nháp (`status="blocked"`) | `tests/test_uc11_cs.py`, `UC11-006`, `UC11-010` |
| **UC-11** | Quên cam kết hoặc sai chính sách bồi hoàn/chiết khấu khi hội thoại nhiều lượt hay sau khi restart | `validate_reply_draft` kiểm `[doc_id §n.m]` + danh mục cam kết (`draft_only`); `CSCaseStore` SQLite + `CSContextCompactor` ghim cam kết và `response_deadline` | `tests/test_uc11_cs.py`, `UC11-004`, `UC11-005`, `UC11-008` |


## Lịch nội dung Marketing (UC-10)

`ContentPlan` kiểm ngày đăng thuộc tháng yêu cầu và khung giờ duy nhất trên mỗi kênh, theo giờ Việt Nam. Các tài liệu Marketing trong `data/kb/` cung cấp nguồn trích dẫn để kiểm sản phẩm, giá, thời hạn khuyến mãi và sự kiện. Bộ `data/marketing/labeled_bad_posts.yaml` có nhãn cho lỗi cấu trúc lịch và lỗi nội dung, làm đầu vào để kiểm evaluator. Phạm vi triển khai từng phần nằm trong đặc tả `docs/uc/UC-10.md`.

Luồng sinh lịch lấy đủ các mục của bốn tài liệu Marketing theo mã qua `HybridRetriever.get_document` và bộ lọc quyền KB dùng chung. Nó lọc sự kiện theo tháng và ưu đãi theo khoảng hiệu lực, bọc dữ liệu nguồn trước khi gọi structured output, rồi kiểm lại tháng, kênh, mã sản phẩm và trích dẫn ưu đãi theo ngày đăng.

`generate_reviewed_content_plan` dùng cùng dữ liệu nguồn qua tất cả các vòng. Validator kiểm giá và điều kiện ưu đãi trong bản nháp lẫn `promotion_claims`, đồng thời đối chiếu ngày, giờ và địa điểm với dòng sự kiện tương ứng trong KB. Khi đọc ngày sự kiện, validator bỏ qua các mốc giờ đã nhận diện, kể cả giờ viết bằng chữ. Các lời chào ưu đãi mua một tặng một hoặc tặng miễn phí được kiểm bằng quy tắc trước bước chấm. Khi bài qua validator, model chấm giọng văn, độ rõ và CTA, rồi trích tên sản phẩm và câu quảng bá ưu đãi từ nội dung. Code xác minh các trích đoạn dựa trên bản nháp, danh mục và nguồn ưu đãi. Chỉ viết lại bài lỗi, tối đa hai vòng và giữ nguyên khung đăng. Nếu không có kết quả chấm hợp lệ hoặc còn lỗi, trả `needs_review` để nhân viên rà soát trước khi trình duyệt.

Trang `/marketing` và trợ lý dùng cùng luồng tạo bản nháp. Chỉ nhân viên sở hữu bản nháp đạt kiểm tra mới trình duyệt. Bản nháp và liên kết phiếu được lưu trong `approvals.db`. `ApprovalService` kiểm trưởng phòng được chỉ định rồi commit quyết định trước khi gọi Google Calendar. Việc ghi lịch dùng ID sự kiện ổn định và giữ nguyên ID lịch đích giữa các lần thử, để tiếp tục sau lỗi ghi một phần. Lỗi đồng bộ giữ nguyên quyết định và chỉ được thử lại bằng thao tác của trưởng phòng.

Phiếu lịch Marketing trên Telegram dẫn tới bản nháp trong Web Workspace qua URL HTTPS cấu hình bằng `OPSAGENT_WEB_URL`. Nếu thiếu URL phù hợp, bot hiển thị mã bản nháp và hướng dẫn mở Lịch Marketing. `ApprovalService` chỉ nhận quyết định cho loại phiếu này qua Web, nên nút Telegram từ thông báo cũ cũng không thể thay đổi phiếu.

Bộ eval UC-10 thu mã lỗi theo số thứ tự bài ngay sau lượt kiểm đầu để đối chiếu cả khi một lịch có nhiều bài cần viết lại.

Khi phòng Tiếp thị đổi trưởng phòng, người gửi có thể chuyển phiếu còn chờ sang trưởng phòng đang hoạt động từ trang Lịch Marketing. Luồng gửi lại giữ nguyên mã phiếu và bản nháp đã lưu. Khi quyết định phiếu còn chờ, dịch vụ kiểm cả người được chỉ định lẫn trưởng phòng hiện tại trong danh bạ.

Trưởng phòng hiện tại có thể mở phiếu đã duyệt còn chờ đồng bộ và thử ghi lại đúng bản nháp, kể cả khi người duyệt ban đầu đã rời vai trò. Luồng thử lại giữ nguyên lịch sử quyết định, lịch đích và ID sự kiện.

## Chuyển hàng kho Gò Vấp → quán (#188)

Quản lý quán tạo `create_stock_request` cho đúng quán mình. `driver` là tài xế thuộc ops/kho_go_vap,
chỉ xem `list_stock_transfers` có driver_user_id của mình; không xem tồn, bán hàng, lương, hoá đơn.
Nhân viên kho dùng staff/ops/kho_go_vap; không bấm nhận thay tài xế hoặc quán.

Trạng thái chuyến: pending_approval → ready → handed_over → in_transit → delivered → received;
trạng thái duyệt lưu riêng ở approval_status. Chỉ trừ kho tại pickup, chỉ cộng quán tại receive.
Phiếu khẩn là ngoại lệ của quy tắc duyệt trước: tồn ≤ 50% mức tối thiểu và số xin ≤ mức tối thiểu,
vào ready ngay, vẫn tạo approval. Không tự duyệt. Từ chối sau pickup gắn needs_explanation, không đảo tồn.
Ngưỡng cấu hình tại config/policy.yaml: stock_transfers.emergency_threshold_ratio.

Các bước giao nhận chỉ qua POST /api/transfers/{request_id}/step (session + CSRF), không thuộc MCP
hoặc allowlist agent. GET /api/transfers và /drivers lọc quyền tại server. Trang /transfers phục vụ
soạn hàng, chuyến của tài xế và hàng đang về. MCP chỉ thêm tool đọc list_stock_transfers.
Phiếu tạo qua trợ lý vẫn qua bản nháp Tạo / Chỉnh sửa trước khi ghi, kể cả khẩn.

Duyệt web và Telegram dùng ApprovalService; ATTACH inventory.db trong transaction cập nhật approvals.db,
lỗi cập nhật kho rollback cả hai. StockTransfers nâng cấp cộng thêm cột và đối soát phiếu cũ bị kẹt.
stock_transfer_events ghi nhật ký giao nhận trong cùng giao dịch; audit JSONL ghi thông tin phiếu,
SKU, lượng, nơi xuất/nhận và người thực hiện. Không tự retry thao tác ghi timeout.

DB đã seed: sao lưu rồi chạy `python -m scripts.upgrade_stock_transfers --data-dir var`.
Tài khoản demo: nhanvien-kho (emp_010), taixe (emp_driver_001); dữ liệu hoàn toàn hư cấu.

### CRM, báo giá và email nháp (UC-05)

Chủ: phuocthuan123vt · UC-05
- **Vấn đề:** nhập trùng khách, model tự điền giá hoặc tạo báo giá vượt hạn mức mà chưa duyệt.
- **Cách làm:** CRM kiểm trùng trong giao dịch SQLite và đối chiếu lại danh sách khách gần giống đã xác nhận. MCP kiểm quyền tầng 2 theo policy và ghi audit cho DOCX, EML và đổi người duyệt. MCP báo giá tự đọc bảng giá, tính lại tiền và yêu cầu đúng trưởng phòng Sales duyệt. Web xác nhận thao tác ghi; Mail MCP chỉ lưu EML kèm DOCX.
- **Lý do chọn:** tách những gì model có thể xem trước khỏi thao tác ghi và gửi. Lời gọi ghi không tự retry khi timeout.
- **Nguồn:** issue #198, `docs/uc/UC-05.md`, hợp đồng MCP trong `docs/contracts.md`.
- **Kiểm chứng:** `tests/api/test_uc05_sales.py` và bộ eval UC-05 (khách trùng, bảng giá, luồng duyệt, CRM tạm ngừng).
- **Giới hạn:** Sheets và Mail được mô phỏng cục bộ, một deal hiện tại mỗi khách, cập nhật danh mục do người phụ trách dữ liệu.
- **AI:** Codex hỗ trợ triển khai, đối chiếu quy ước repo và chạy lint, eval, test tích hợp.

### Trang CRM, dữ liệu trình diễn và trang chủ

- **Vấn đề:** trang Bán hàng bắt gõ mã khách, mã SKU; dữ liệu mẫu cố định ở 28/10/2026 nên các câu "tuần này" trả về rỗng; menu và câu gợi ý dẫn tới việc bị từ chối quyền.
- **Cách làm:** `src/opsagent/sales/board.py` cấp dữ liệu đọc cho `web/crm.js` (danh sách, hồ sơ khách, bảng cơ hội, báo giá) qua `/api/sales/uc05/board/*`, kiểm quyền và phạm vi ở server. `scripts/seed.py --demo` (`scripts/demo_data.py`) sinh dữ liệu theo ngày thật, cùng ngày cho cùng kết quả; eval vẫn dùng bộ gốc với `OPSAGENT_TODAY=2026-10-28`. `/api/actions` trả thêm `askable` để giao diện ẩn gợi ý ngoài quyền. Khối ngữ cảnh gửi model có `not_permitted_actions` để model không tự chọn việc ngoài quyền; quyền vẫn do policy quyết định, danh sách này không cấp hay bớt quyền. `/api/home/brief` trả `null` cho nhóm số liệu người xem không có quyền.
- **Lý do chọn:** tách dữ liệu trình diễn khỏi dữ liệu eval để không đổi đáp án khi chỉnh bản demo.
- **Kiểm chứng:** `tests/test_sales_board.py`, `tests/test_demo_data.py`, `tests/policy/test_engine.py`.
- **Giới hạn:** chưa sửa được liên hệ của khách đã có; mỗi khách một cơ hội; sau khi duyệt chiết khấu, nhân viên phải bấm "Lưu báo giá" để tạo tệp.
