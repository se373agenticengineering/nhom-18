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

## Theo lớp harness

Mỗi lớp harness một dòng; thêm dòng khi thành phần đầu tiên của lớp đó có code. Mục chi tiết viết bên dưới bảng.

| Lớp | Thành phần | Code | Mục |
|---|---|---|---|
| loop / termination | Agent loop 5 chặng, 5 điều kiện dừng | `src/opsagent/core/loop.py`, `src/opsagent/core/stop.py` | [Agent loop](#agent-loop-và-điều-kiện-dừng) |
| verification | Grounding số liệu | `src/opsagent/core/grounding.py` | [Grounding](#grounding-số-liệu) |
| tools | Kết quả tool có trạng thái rõ | `src/opsagent/core/schemas.py` (`ToolResult`, `ErrorInfo`), `src/opsagent/core/tools.py` (`ToolRegistry`), `src/opsagent/core/loop.py` (`_execute`) | [Tool](#kết-quả-tool-có-trạng-thái-rõ) |
| handoff | Bàn giao cho người | `src/opsagent/core/loop.py` (`Handoff`) | [Bàn giao](#bàn-giao-cho-người) |
| context | Ngôn ngữ trong prompt | `AGENTS.md` | [Ngôn ngữ](#ngôn-ngữ-trong-prompt) |
| retrieval | Chunk theo điều khoản, BM25 kết hợp dense (RRF), rerank, lọc quyền trong truy vấn, tool `kb_search` (UC-02) | `src/opsagent/rag/chunker.py`, `src/opsagent/rag/retriever.py` (`HybridRetriever`), `src/opsagent/rag/access.py` (`access_where`), `src/opsagent/rag/tool.py` (`make_kb_search`) | _chưa viết, phuocthuan123vt bổ sung_ |
| verification | Kiểm trích dẫn của `sop_qa` (UC-02) | PR #132 (đang mở) | _chưa viết, phuocthuan123vt bổ sung_ |
| memory, state, workflow, permission, logging, human approval | _chưa có_ | | |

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

---

<!-- Mẫu một mục: chép khối dưới đây, thay nội dung.

### <Tên thành phần>
Chủ: <username> · UC-xx | dùng chung
Cùng làm: <username> (<phần việc>)   ← bỏ dòng này nếu không có

- **Vấn đề:**
- **Cách làm:**
- **Lý do chọn:**
- **Nguồn:**
- **Kiểm chứng:**
- **Giới hạn:**
- **AI:** (nếu có)
-->
