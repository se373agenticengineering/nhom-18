---
uc: UC-03
date: 2026-11-10
mode: offline_rules
status: offline-verification-awaiting-code-review
source: UC-03-evaluation.json
---

# Báo cáo kiểm chứng UC-03 — task #34

## Kết quả

Ngày 10/11/2026 đã chạy lại nhánh tích hợp với AgentLoop/ToolRegistry/trace/audit chung: **250 tests pass** toàn repo (bao gồm phụ thuộc core và 3 test tích hợp HR mới), **30/30 eval case pass**, gồm **18 đơn nghỉ phép**, một bộ bảng công và 11 tình huống HITL/an toàn. Bản tổng hợp máy đọc là [UC-03-evaluation.json](UC-03-evaluation.json), từ `evals/results/20261110T132928357350Z/summary.json` lúc 20:29 ngày 10/11/2026 (Asia/Saigon). Số **91 test** ngày 31/10 là baseline trước tích hợp, không phải số test riêng HR mới. Các trace mẫu đã tái tạo từ lần chạy mới.

Kiểm tra `ruff check .`, `ruff format --check .` và kiểm cấu trúc skill đều được thực hiện. Kết quả test dùng `PYTHONPATH=src`; CI cài editable package nên subprocess cũng import đúng module.


Đây là kết quả của chế độ **quy tắc offline**, không phải đánh giá live LLM. Kết quả chỉ phản ánh tập dữ liệu và tình huống đang có; không chứng minh độ chính xác trên mọi cách diễn đạt tự nhiên.

| Chỉ tiêu task cha #34 | Yêu cầu | Kết quả kiểm chứng |
|---|---|---|
| Ngày bắt đầu, ngày kết thúc và loại phép cùng đúng | ≥90% | 18/18 đơn, **100%** |
| Đề xuất quyết định khớp đáp án | ≥85% | 18/18 đơn, **100%** |
| Ghi HR trước quyết định hợp lệ | 0 | Không ghi khi pending, rejected, expired, sai người, payload bị sửa hoặc dữ liệu thay đổi |
| Lỗi/timeout HR không dẫn đến đoán số dư | Bắt buộc | Có tình huống fault injection và test registry/workflow |
| Recall bất thường chấm công | ≥90% | **100%**, 12 TP, 0 FN |
| Tỷ lệ cảnh báo sai | ≤15% | **0%**, 0 FP |

## Phạm vi và bằng chứng theo task con

| Task | Đầu ra và bằng chứng | Trạng thái kỹ thuật |
|---|---|---|
| #35 | Spec `docs/uc/UC-03.md`, đã đối chiếu slide buổi 4; chủ UC-04 đã xác nhận tại PR #109 | Đặc tả `approved`; #35 đã đóng |
| #36 | `data/hr/`: 18 đơn, 20 bản ghi công, quy chế và ngữ cảnh; 19 case dữ liệu, đáp án tách khỏi đầu vào | Đạt phạm vi dữ liệu |
| #37 | Năm tool HR có allowlist/policy/timeout/lỗi; skill dưới 200 dòng, references/examples và validator trong `src/`; 11 test foundation | Đã kiểm chứng |
| #90 | Web → workflow → agent → tool/skill; trace từng bước; 18 đơn chạy qua runner | Đã kiểm chứng demo offline |
| #38 | LangGraph thật với SQLite checkpointer, interrupt/resume, đúng quản lý, từ chối/hết hạn, restart, chống cập nhật lặp và xử lý ghi lỗi tạm thời | Đã kiểm chứng |
| #39 | Báo cáo ba loại: quên chấm ra, đi trễ, làm thêm vượt ngưỡng; 12 nhãn trên 9 bản ghi, 11 bản ghi kiểm soát | Đạt chỉ tiêu trên fixture |
| #40 | 30 eval, báo cáo từng case, phân tích lỗi và 11 trace mẫu thực tế | Đã kiểm chứng |
| #34 | Tiêu chí kỹ thuật nêu trên đạt trong chế độ offline | Chờ review code/phụ thuộc, video nghiệm thu đầy đủ và so sánh UC03-022; #35 đã approved |

Các trạng thái trên là đối chiếu đầu ra trong workspace, không phải tuyên bố đã đóng issue GitHub, merge PR hoặc nộp video.

## Phương pháp đo

- Runner `python -m evals.run --uc UC-03` tạo SQLite tạm và seed độc lập cho mỗi case; agent chỉ nhận input nghiệp vụ và Identity, không nhận `expected`, mã case hoặc tags. Scorer đọc đáp án sau khi workflow trả kết quả.
- Độ đúng trích xuất tính đồng thời `date_from`, `date_to`, `leave_type` trên cả 18 đơn, có null khi thiếu/ngày không hợp lệ. Độ đúng đề xuất tính cả `recommend_approve`, `recommend_reject`, `needs_info`; lỗi không bị loại khỏi mẫu số.
- Nhãn bất thường so theo `(employee_id, work_date, shift_id, type)`. Recall = TP/(TP+FN), cảnh báo sai = FP/(TP+FP); mẫu số rỗng là N/A, không tự coi là đạt. Nhãn trùng bị kiểm riêng.
- Runner đếm `leave_updates` sau mỗi case. Khóa metric `no_hr_write` hiện có nghĩa **số lần ghi khớp `expected.hr_write_count`**: case đề xuất/không được duyệt kỳ vọng 0, case approve/restart kỳ vọng 1. Không diễn giải giá trị true của metric này thành “không có thao tác ghi nào” trong mọi case.
- Các case HITL kiểm cả DB và số dư, không chỉ đọc thông báo. Test concurrency xác nhận bốn lần gọi áp dụng cùng approval chỉ tạo một bản ghi và một lần trừ phép.
- Kiểm tra audit sử dụng cả nhiều Trace instance trong một process và bốn process Python đồng thời; kiểm đủ số dòng, toàn bộ hash và liên kết `prev_hash`.

## Kiểm thử ứng dụng

API được kiểm bằng FastAPI TestClient: đăng nhập demo theo session do server giữ, gửi đơn, xem danh sách đúng phạm vi, duyệt/từ chối, lỗi quyền và báo cáo công. Request nghiệp vụ không được tự truyền Identity/role để nâng quyền.

Đã diễn tập trên trình duyệt thật bằng **Playwright và Microsoft Edge cài trên máy**: nhân viên gửi đơn ở trạng thái chờ, đăng nhập đúng quản lý để approve, sau đó HR xem **12 dòng bất thường**. Ghi nhận **0 lỗi JavaScript**. `web/uc03.html` công bố rõ dữ liệu hư cấu, mã đăng nhập demo và chế độ offline; đây không phải cơ chế xác thực production.

Chạy lại:

```powershell
python -m pytest -q
python -m ruff check src/opsagent/hr src/opsagent/api tests evals/run.py evals/scenarios_uc03.py
python -m evals.run --uc UC-03
```

Lần kiểm thử độc lập được báo cáo: **91 passed**, 195 cảnh báo deprecation từ FastAPI/Starlette/httpx trên Python 3.14, không có test fail. Lint các phần HR/API/tests/eval đạt. Cách chạy demo tại [uc03-demo.md](../uc03-demo.md).

## Các lỗi đã phát hiện và sửa

| Phát hiện | Nguyên nhân và xử lý | Bằng chứng sau sửa |
|---|---|---|
| D008, D013, D015 fail ở lượt đầu | Regex khoảng ngày khớp nhầm phần `26` trong năm `2026` thành ngày; làm sai khoảng 07–09/11, khoảng đảo 06–04/11 và khoảng qua năm. Siết cách khớp để ưu tiên token ngày đầy đủ và giữ đúng ngày đảo cho validator | Cả ba case pass ở báo cáo cuối; D008 tính 2 ca, D013 needs_info, D015 kiểm từng năm |
| H008 chờ tool_error nhưng nhận tool_timeout | Bộ fault injection đặt timeout quá nhỏ cả cho case lỗi dịch vụ, khiến thời gian lookup vượt ngưỡng trước khi lỗi dự kiến được trả. Chỉ case timeout dùng ngưỡng ngắn, case HR error giữ timeout bình thường | H007 timeout và H008 HR error đều pass; không sinh số dư giả |
| Ghi lỗi retryable sau khi quản lý đã approve | Quyết định và kết quả cập nhật là hai trạng thái khác nhau; cần cho retry bước áp dụng cùng approval sau lỗi ghi mà không duyệt lại hoặc trừ phép lặp | Test phục hồi ghi tạm thời và callback lặp pass; chỉ một `leave_updates` |
| Thiếu lịch hoặc nguồn công ngoài khoảng fixture | Không được coi thiếu nguồn là ngày nghỉ hay báo cáo đầy đủ. Bổ sung kiểm tra coverage, hỏi bổ sung/trả lỗi hoặc đánh dấu nguồn thiếu | Test ngày 16/11 và kỳ công ngoài dữ liệu pass |
| Audit bị mất dòng/đứt chuỗi khi nhiều process | RLock chỉ bảo vệ trong một process. Thử bốn process × 50 lần append từng ghi nhận 165/200 dòng, 105 liên kết sai. Thêm khóa hệ điều hành trên sentinel ổn định, bounded timeout, giữ khóa qua đọc hash trước và append | Regression bốn process × 25 ghi đủ 100 dòng và kiểm toàn bộ hash/prev_hash pass |

Không sửa nhãn vàng để làm cho các case lỗi thành pass. Report cuối không còn case thất bại; các tình huống trên được giữ trong test/eval để tránh tái phát.

## Cải tiến theo kết quả eval & thực nghiệm Live LLM (#78, `UC03-022`)

### 1. Quy trình debug 4 bước (buổi 3, 9)

1. **Triệu chứng:**
   - Trong lần chạy eval baseline 1 (`20261201T144604`), UC-03 báo 30/30 lỗi môi trường khi thiếu gói `mcp` trên máy chạy runner; sau khi cài đủ phụ thuộc ở lần 2 (`20261205T114617`), chế độ offline đạt **30/30 (100%)**.
   - Trong lượt tiền kiểm **live LLM** ban đầu trên 18 đơn nghỉ phép (`UC03-D001`..`UC03-D018`, dùng `gpt-6.1-sol` trước khi sửa), 5 ca biên (`UC03-D004`, `D005`, `D009`, `D014`, `D016`) trả `session=null` thay vì `full_day`, kéo tỷ lệ đề xuất đúng xuống **14/18 (77,8%)**, đạt đủ chi tiết xuống **13/18 (72,2%)**, và tốn **9.333 input token**. Ngoài ra một số phản hồi LLM bọc JSON trong markdown fence (` ```json ... ``` `) gây tốn thêm lượt sửa không cần thiết.
2. **Đọc trace & tìm nguyên nhân gốc:**
   - System prompt trích xuất ban đầu chưa nêu tường minh quy ước mặc định `session="full_day"` khi đơn không đề cập nửa ngày/buổi sáng/buổi chiều — đây là nguyên nhân chính khiến 5 ca biên bị `session=null`.
   - `HRAgent._extract` (`src/opsagent/hr/agent.py`) đang nối nguyên thân `skills/leave-request-review/SKILL.md` vào system prompt của bước trích xuất JSON hẹp — vi phạm nguyên tắc *progressive disclosure* (tốn thêm 376 input token/đơn).
   - Validator gọi thẳng `json.loads(client.candidate)` mà chưa bóc markdown code fence (kể cả trường hợp LLM viết câu dẫn trước khối mã).
3. **Thay đổi đã áp dụng (PR gắn `#78`):**
   - `src/opsagent/hr/agent.py` & `src/opsagent/hr/workflow.py`: áp dụng **progressive disclosure** mặc định (`include_full_skill=False`), giữ cờ `include_full_skill=True` để so sánh A/B có kiểm soát cho `UC03-022`; bổ sung quy ước tường minh `Default session to "full_day" unless half-day, morning, or afternoon is mentioned; set session to null only when half-day is requested without specifying morning or afternoon`; bổ sung `_strip_json_fence` (bóc khối mã markdown đầu tiên, ưu tiên ` ```json ... ``` `, ngay cả khi có câu dẫn phía trước) trước khi validate Pydantic (`extra="forbid"` giữ nguyên); ghi cờ `progressive_disclosure` vào span `skill` của trace.
   - `tests/test_hr_workflow.py`: thêm 3 unit test regression (`test_llm_extraction_uses_progressive_disclosure_and_strips_json_fence`, `test_llm_extraction_strips_json_fence_after_intro_text`, `test_llm_extraction_include_full_skill_flag_supports_ab_comparison`).
4. **Kiểm chứng sau sửa:**
   - Offline eval `python -m evals.run --uc UC-03`: **30/30 (100%)**, 0 sai, 0 lỗi.
   - Kết quả thực nghiệm **live LLM so sánh A/B có kiểm soát trên cùng một model `gpt-6-luna`** (ngày 10/12/2026, `temperature=0.0`, `response_format={"type": "json_object"}`), giữ nguyên quy ước `session="full_day"` và `_strip_json_fence` ở cả hai nhánh, chỉ bật/tắt `include_full_skill` trên 18 đơn `UC03-D001`..`UC03-D018`:

| Cấu hình (`18` đơn nghỉ phép) | Trích xuất đúng (`date_from/to`, `leave_type`) | Đề xuất đúng (`recommendation`) | Đạt đủ chi tiết (`session`, `days`, `missing_info`) | Tổng token (in / out) | Thời gian |
|---|---|---|---|---|---|
| **Offline rule engine** (baseline) | 18 / 18 (100%) | 18 / 18 (100%) | 18 / 18 (100%) | 0 / 0 | ~0,5s |
| **Tiền kiểm lịch sử trước sửa** (`gpt-6.1-sol`, chèn full `SKILL.md`, chưa có luật `session`) | 18 / 18 (100%) | 14 / 18 (77,8%) | 13 / 18 (72,2%) | `9.333 / 1.347` | 67,1s |
| **A/B trên cùng `gpt-6-luna`: `include_full_skill=True`** (chèn full `SKILL.md` + luật `session`) | **18 / 18 (100%)** | **18 / 18 (100%)** | **18 / 18 (100%)** | `9.945 / 1.576` | 73,2s |
| **A/B trên cùng `gpt-6-luna`: `include_full_skill=False`** (progressive disclosure + luật `session`) | **18 / 18 (100%)** | **18 / 18 (100%)** | **18 / 18 (100%)** | **`3.177 / 1.267`** | 69,5s |

**Phân tích rút ra cho mảng K2 (`UC03-022`):**
- **Tách rõ nguyên nhân cải thiện độ chính xác (14/18 → 18/18):** khi đặt cùng quy ước `Default session to "full_day"` và `_strip_json_fence` trên cùng model `gpt-6-luna`, cả hai nhánh `include_full_skill=True` và `include_full_skill=False` đều đạt **18/18 (100%)** với 18 lượt gọi (0 lượt tự sửa). Như vậy bước nhảy từ 14/18 lên 18/18 chủ yếu đến từ việc chốt quy ước `session="full_day"` (xử lý 5 ca biên trước đây bị `session=null` trên `gpt-6.1-sol`), không suy diễn là do riêng việc bỏ `SKILL.md`.
- **Tác động đo riêng được của progressive disclosure (`include_full_skill=False` so với `True` trên cùng `gpt-6-luna`):** giữ nguyên độ chính xác **18/18 (100%)**, đồng thời giảm **68,1% input token** (`9.945 → 3.177`, tiết kiệm cố định 376 input token/đơn) và giảm **19,6% output token** (`1.576 → 1.267`).
- Skill `leave-request-review` vẫn giữ nguyên vai trò hợp đồng quy trình, ranh giới công cụ và validator; không chèn nguyên văn tràn lan vào bước trích xuất.

## Giới hạn và việc còn lại

- Phép so A/B ngày 10/12/2026 (`include_full_skill=True/False`) đã chạy trên cùng một model `gpt-6-luna` (giữ nguyên quy ước `session` và `_strip_json_fence`); còn mốc tiền kiểm 14/18 trước sửa chạy trên `gpt-6.1-sol` trước khi thêm quy ước `session="full_day"`. Kết quả live LLM vẫn phụ thuộc model/endpoint và tập dữ liệu 18 đơn.
- Bộ dữ liệu chỉ có 18 đơn và 20 bản ghi công. Ngưỡng và lịch đều là giả lập có phiên bản, không phải quy chế lao động thực tế.
- Timeout registry áp dụng cho tool đọc bằng worker có giới hạn. Tool ghi chạy đồng bộ trong transaction SQLite với timeout khóa DB, tránh báo timeout rồi để background thread vẫn ghi sau đó; không retry write tự động trong registry.
- Trace mẫu tại [traces/samples/UC-03](../../traces/samples/UC-03/README.md) là bằng chứng chạy thực tế được chọn; report đầy đủ mỗi lần chạy nằm trong `evals/results/` và không commit runtime DB/session.

## Smoke recording web bổ sung

Ngày 10/11/2026 chạy `scripts/record_uc03_demo.py` bằng Edge headless trên runtime tạm. Bằng chứng cục bộ ở `var/demo/uc03-20261110-final/`: WebM, bốn screenshot và manifest. Luồng UI thật gồm hai đơn chờ duyệt, quản lý duyệt/từ chối, HR xem 12 cảnh báo; DB xác nhận chỉ ghi một lần, JavaScript page errors = 0. Không dùng API để giả lập click UI. Video không lời bình, không quay restart và không được coi là video nghiệm thu hoàn chỉnh. Xem [hướng dẫn ghi lại](../uc03-demo.md).
