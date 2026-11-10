---
title: Hoàn thiện UC-03 (#34)
status: in-progress
priority: P1
effort: medium
branch: main
tags: [hr, uc03, hitl]
created: 2026-10-31
---

# Hoàn thiện UC-03 (#34)

Ngày: 31/10/2026. Trạng thái: đã kiểm chứng phần kỹ thuật, chờ review #35. Phạm vi: #35–#40 và #90. Tiến độ checklist: **7/9 mục**; không coi task cha hoàn thành khi spec chưa được phê duyệt.

## Yêu cầu và giới hạn

Đầu ra: HR tools/skill, workflow LangGraph + SQLite interrupt/resume, web app FastAPI, rà soát chấm công, eval runner và trace mẫu. Chỉ dữ liệu hư cấu; không tool chi tiền; danh tính lấy từ session server; không lấy quyền từ tin nhắn. Không sửa backlog đang có thay đổi riêng. Không tự phê duyệt spec hoặc tự nhận reviewer UC-04 đã approve.

## Thứ tự thực hiện

- [x] #36: 18 đơn, 20 bản ghi công, 19 case YAML; kiểm tra dữ liệu pass.
- [x] #37: schemas, repository SQLite, registry có policy/timeout/lỗi, skill + validator; 11 test foundation.
- [x] #90: trích ngày tự nhiên và vòng agent dùng tool/skill; web gửi yêu cầu, trace từng bước; 18 eval đơn và trình duyệt thật.
- [x] #38: hàng đợi duyệt đúng quản lý, checkpoint bền vững, từ chối/hết hạn/chống ghi lặp và kiểm lại dữ liệu; kiểm phục hồi lỗi ghi.
- [x] #39: báo cáo ba loại bất thường; recall 100%, cảnh báo sai 0%, 12 TP/0 FP/0 FN trên fixture.
- [x] #40: toàn bộ 18 đơn và 11 tình huống an toàn/HITL, tổng 30/30 eval; report và 11 trace mẫu, có phân tích lỗi.
- [x] Kiểm tra kỹ thuật/regression, lint, ứng dụng: 91 tests pass; Playwright/Edge duyệt đơn và xem 12 bất thường, 0 lỗi JS.
- [x] #35: reviewer UC-04 đã APPROVED PR #109; cập nhật trạng thái đặc tả theo review.
- [ ] #34: đối chiếu toàn bộ tiêu chí; chỉ hoàn tất sau khi task con đạt.

## Kiến trúc và giao diện nội bộ dự kiến

`opsagent.hr.schemas`: Identity từ contract, LeaveRequest/LeaveDecision, errors.
`opsagent.hr.repository.HRRepository(db_path, fixture_dir)` và `seed()`.
`opsagent.hr.tools.HRTools(repository, trace)` với `call(name, identity, **kwargs)`; whitelist năm tool HR, kết quả dict hoặc lỗi có code rõ.
`opsagent.hr.agent.HRAgent(tools)` với `review(identity, message, submitted_at, run_id)` và `attendance(identity, branch, date_from, date_to, run_id)`.
`opsagent.hr.workflow.HRWorkflow(data_dir, fixture_dir)` cung cấp review/request/resume/list APIs cho FastAPI và eval; dùng graph thật, SqliteSaver, checkpointer và repository cùng thư mục runtime. Runtime mặc định `var/uc03`, không commit DB/session.
`opsagent.api.app:create_app` sử dụng server-side demo session từ mã đăng nhập hư cấu; không nhận Identity/role từ request nghiệp vụ.
`evals.run --uc UC-03`: nạp YAML nhưng agent chỉ nhận input/identity, scorer đọc expected riêng; reset dữ liệu độc lập, lỗi/thiếu runner UC khác báo rõ.

Kiểm tra: test fixture + unit + integration restart/resume/authorization/idempotency + TestClient web; chạy eval thực thi không đọc nhãn vàng. Chế độ demo deterministic offline phải công bố rõ, không trình bày như kết quả live LLM. Chế độ LLM nếu có phải dùng wrapper cấu hình, không yêu cầu token cho tests.

## Kết quả sync-back và việc còn lại

Đã rà toàn bộ checklist trong kế hoạch này; không có tệp `phase-XX-*.md` khác trong `plans/` cần đồng bộ. Công cụ Claude Tasks không có trong phiên này; tiến độ lưu trong checklist Git-tracked thay vì tuyên bố đã cập nhật task ngoài ứng dụng.

Bằng chứng: `docs/reports/UC-03-evaluation.json`, `docs/reports/UC-03-evaluation.md`, `traces/samples/UC-03/README.md`. Số liệu là offline, chưa đánh giá live LLM hoặc so sánh quality/efficiency có/không skill.

Phần kỹ thuật #36/#37/#90/#38/#39/#40 có bằng chứng offline; không tự đóng issue hay merge PR. Đặc tả #35 đã được chủ UC-04 approve tại PR #109. PR #116 đã chuyển đường gọi HR qua AgentLoop/ToolRegistry và trace/audit chung theo góp ý; vẫn chờ review code và các phụ thuộc #100/#104/#107. Còn thiếu video và phép so sánh UC03-022 cùng model có/không skill; #34 chưa hoàn tất nghiệm thu.

## Cập nhật theo review ngày 10/11/2026

- [x] Đồng bộ main và các commit phụ thuộc #104/#107/#100 vào nhánh PR #116 để review tích hợp; không merge main.
- [x] Gọi tool đọc/extraction qua AgentLoop, ToolRegistry dùng allowlist YAML; update_leave nằm trong approval_tools.
- [x] Dùng shared Identity/ErrorInfo; ghi trace/audit bằng module dùng chung, giữ redaction và khóa audit đa tiến trình.
- [x] Regression toàn repo 250 tests pass; eval offline 30/30, trích xuất/đề xuất/recall 100%, false alert 0%.
- [x] Tái tạo report và 11 trace mẫu, cập nhật spec theo APPROVED tại PR #109.
- [ ] Người phụ trách review code và các phụ thuộc approve trước merge.
- [ ] Video nghiệm thu và phép so sánh UC03-022 cùng model có/không skill; chưa có bằng chứng live LLM.

- [x] Smoke video thực tế trên web: nhân viên gửi đơn, quản lý duyệt/từ chối, HR xem 12 cảnh báo; một HR write, không JS page error. Script tái lập và manifest, video ở runtime ignored.
- [ ] Video nghiệm thu hoàn chỉnh có lời bình/restart theo rubric; smoke video chỉ là bằng chứng bổ sung.
