# UC-03: chạy demo và nghiệm thu #34

Ngày cập nhật: 31/10/2026. Tất cả nhân viên, quy chế, đơn và bảng công đều hư cấu.

## Khởi động

Chạy từ thư mục gốc repo, Python 3.11+:

```powershell
python -m pip install -e ".[dev]"
python -m uvicorn opsagent.api.app:app --host 127.0.0.1 --port 8000
```

Mở `http://127.0.0.1:8000`. Ứng dụng tự tạo `var/uc03/hr.db` và `checkpoints.db` từ fixture nếu DB mới; **không seed lại** khi khởi động để giữ đơn và checkpoint. Demo chỉ phục vụ localhost. Không triển khai public: mã demo là dữ liệu công khai, không phải mật khẩu production.

Chế độ mặc định: `offline_deterministic`, không gọi provider, không cần `.env` hay token. `HRAgent(tools, llm=client)` và `HRWorkflow(..., llm=client)` hỗ trợ client theo giao diện `core.llm.BaseLLMClient.generate` từ hạ tầng chung: JSON extraction, tối đa hai lần sửa sau lần gọi đầu, schema kiểm bằng code, usage chỉ ghi khi client cung cấp. Chưa chạy live provider và chưa có số liệu độ đúng của LLM thật. Không tự fallback sang quy tắc khi client đã cấu hình bị lỗi.

## Demo theo task

| Vai trò | Mã đăng nhập hư cấu |
|---|---|
| Nhân viên còn 5 ngày phép | `nhanvien-012` |
| Nhân viên còn 1 ngày phép | `nhanvien-014` |
| Nhân viên hết phép | `nhanvien-015` |
| Quản lý trực tiếp Quận 1 | `quanly-q1` |
| Quản lý kho, không có quyền duyệt thay Quận 1 | `quanly-kho` |
| HR manager xem báo cáo | `nhansu` |

1. Đăng nhập `nhanvien-012`, gửi “Cho em nghỉ phép năm ngày 02/11/2026”. Xem đề xuất, số ngày và căn cứ. Không bật gửi duyệt thì chỉ tạo đề xuất, không ghi phép (#90).
2. Gửi đơn có chọn yêu cầu quản lý duyệt. Trạng thái `waiting_approval`; số dư vẫn 5 (#38).
3. Đăng xuất, đăng nhập `quanly-q1`. Chọn Duyệt trong hàng đợi: ghi một bản cập nhật và số dư còn 4. Bấm lặp không trừ lần hai. Thử một đơn khác và Từ chối: không ghi HR.
4. Để một đơn chờ, dừng uvicorn bằng Ctrl+C rồi chạy lại cùng thư mục runtime. Đăng nhập lại quản lý, quyết định đơn cũ; graph resume đúng checkpoint.
5. Đăng nhập `nhansu`, rà soát chi nhánh `q1`, từ `2026-11-02` đến `2026-11-09`. Báo cáo có 12 cảnh báo thuộc ba loại: quên chấm ra, đi trễ và làm thêm vượt ngưỡng (#39).

Múi giờ và ngày tương đối dùng thời điểm gửi; trường `submitted_at` chỉ là thời điểm nghiệp vụ demo, không được dùng để kéo dài thời hạn duyệt. Approval mới hết hạn sau 48 giờ theo thời gian server. Session HTTP nằm trong bộ nhớ nên sau restart cần đăng nhập lại; checkpoint và dữ liệu HR nằm trên đĩa.

Gateway dùng cookie session ngẫu nhiên, HttpOnly/SameSite strict, CSRF token và kiểm origin. Danh tính/role do server nạp từ nhân viên, không nhận Identity trong nội dung request nghiệp vụ. Đây là biện pháp cô lập demo, không thay adapter xác thực thật.

## Lệnh kiểm tra

```powershell
python -m pytest -q
python -m ruff check src/opsagent/hr src/opsagent/api/app.py evals tests
python -m evals.run --uc UC-03
```

Runner reset runtime riêng cho từng case, gọi workflow ứng dụng thật, chỉ scorer đọc `expected`. Kết quả và trace nằm ở `evals/results/<timestamp>/`; exit code khác 0 nếu có case lỗi hoặc không đạt ngưỡng. `--all` chạy UC đã hỗ trợ, nhưng báo lỗi nếu phát hiện UC khác chưa có scorer, không âm thầm bỏ qua.

Case `UC03-D001`–`D018` là toàn bộ 18 đơn (vượt 15); D019 là bảng công; H001–H011 là tình huống vận hành/an toàn. Parser không đọc `leave_requests.json` hoặc `expected` để chọn đáp án. Đầu vào mới ngoài fixture chưa được cam kết độ đúng; không suy rộng kết quả benchmark này thành chất lượng ngôn ngữ tổng quát.

## Đối chiếu Scope và Acceptance Criteria

| Task | Đầu ra | Kiểm chứng |
|---|---|---|
| #35 Spec | `docs/uc/UC-03.md`, đủ template và đối chiếu slide | Còn chờ chủ UC-04 review/approved; không tự phê duyệt |
| #36 Dữ liệu | `data/hr/`, 18 đơn có nhãn, 20 bản ghi công, 19 case dữ liệu | `tests/test_uc03_fixtures.py`: ngày tự nhiên, số dư từng năm, ba loại bất thường và mẫu biên |
| #37 Tools/skill | Năm tool trong `HRTools`; skill <200 dòng, 7 bước, references/examples, validator trong `src/` | `test_hr_tools.py`: trigger, false-trigger, functional, safety, timeout, retry, lỗi HR và không lộ lương |
| #90 Luồng ứng dụng → agent | FastAPI + web → HRWorkflow → HRAgent + tool/skill; JSONL từng bước | `test_hr_api.py` tích hợp thật; D001–D018 chạy bằng một lệnh eval; demo bước 1 |
| #38 HITL | Approval đúng quản lý, LangGraph `interrupt`/`Command(resume)`, SQLite checkpoint, giao dịch ghi một lần | Tests workflow/API; H001–H006/H009–H011: pending/reject không ghi, sai người/tamper/stale/expired bị chặn, restart và callback lặp |
| #39 Chấm công | Báo cáo chứng cứ để HR kiểm tra, không tự sửa công | D019; `test_attendance_three_types_thresholds_and_cross_midnight` |
| #40 Eval/trace | 30 case gồm đủ 18 đơn và 11 case an toàn, report và trace mẫu | `docs/reports/UC-03-evaluation.md`, `traces/samples/UC-03/`; có phân tích lỗi và regression |
| #34 Task cha | Trích ngày/loại ≥90%, đề xuất ≥85%, recall ≥90%, cảnh báo sai ≤15%; không cập nhật trước duyệt | Chỉ coi hoàn tất toàn bộ khi có bằng chứng kỹ thuật và #35 đã approved; trạng thái GitHub không tự thay đổi khi tests pass |

## Lưu ý tích hợp hạ tầng chung

PR #99 (contracts/template), #104 (core LLM) và #108 (company seed) là phần việc khác đang có nhánh riêng. Module HR hiện cô lập DB/fixture để chạy độc lập trên main; các tên trường danh tính, ErrorInfo và approval giữ contract. Khi contracts/core merge, thay schema adapter cục bộ bằng import chung sau khi chạy regression; không merge thay công việc của chủ hạ tầng trong task này.

Tool HR được đăng ký tại `HRTools.handlers`; định nghĩa allowlist/action ở `agents/hr/agent.yaml`. Đây là registry cục bộ cho Phase 1–2; MCP stdio adapter là phần chuyển đổi hạ tầng phase sau theo backlog, chưa tuyên bố đã có server MCP. Lệnh chi và tool chi tiền hoàn toàn ngoài phạm vi.

Trace từng run ở `var/uc03/traces/<date>/<run_id>.jsonl`; audit append-only kèm hash chain tại `var/uc03/traces/audit.jsonl`. Không ghi lý do nghỉ/tin nhắn hay ghi chú nhạy cảm vào trace công khai. Chỉ mẫu hư cấu được chọn vào `traces/samples/UC-03/`, không commit DB hoặc session runtime.

Thiết kế `interrupt`/resume được đối chiếu với [tài liệu LangGraph chính thức](https://reference.langchain.com/python/langgraph/types/interrupt): node chứa interrupt có thể chạy lại, nên bước tạo approval tách riêng và thao tác ghi phải idempotent.
