# UC-06 — Ghi chú chuẩn bị trình bày và vấn đáp (issue #96)

Người trình bày: chủ UC-06 (`ngocxuyen0629`). Mọi ý dưới đây trỏ tới code hoặc số liệu có thật trong repo; chỗ chưa làm được nói rõ ở mục 5.

## 1. Một câu mô tả

Người dùng nhắn "mỗi sáng thứ Hai gửi báo cáo tuần cho tôi"; hệ thống chuyển thành `ScheduledJob` rồi đọc lại để xác nhận. Đến kỳ, scheduler chỉ kích hoạt, workflow lấy 5 nhóm số liệu có checkpoint và gửi **đúng một lần mỗi kỳ**.

## 2. Ba câu hỏi chắc chắn bị hỏi

| Câu hỏi | Trả lời | Chỉ vào đâu |
|---|---|---|
| **Ai quyết bước tiếp theo?** | Code, không phải LLM. Đồ thị LangGraph cố định: `claim → collect ×5 → compose → validate → [template_only] → send → mark_sent`. LLM chỉ làm hai việc: hiểu câu tự nhiên thành `JobDraft` (luồng A) và viết đoạn nhận xét ngắn (luồng B). Cron, giới hạn, người nhận đều do code kiểm. | `src/opsagent/graph/report.py`, `src/opsagent/scheduler/service.py` |
| **Ai giữ state?** | Ba loại tách bạch. (1) Dài hạn: bảng `jobs` và `job_runs` trong SQLite; `job_runs` là nguồn sự thật cho "kỳ này đã gửi chưa". (2) Một lần chạy: checkpoint LangGraph `var/checkpoints.db`, `thread_id = run_id`. (3) Ngữ cảnh LLM: chỉ `MetricSection` đã chuẩn hoá, không có lịch sử chat. | `src/opsagent/scheduler/runs.py`, `store.py` |
| **Ai dừng vòng lặp?** | Giới hạn bằng code ở mọi vòng: sửa nhận xét tối đa 2 lần rồi `template_only`; gửi lại tối đa theo `SEND_RETRIES`; mỗi `job_id:period` chỉ một run (khoá UNIQUE); job không được tạo job; tối đa 5 job mỗi người; lịch dưới 5 phút bị từ chối, dưới 60 phút phải có người duyệt. | `config/policy.yaml`, `report.py` (`LLM_RETRIES`, `SOURCE_RETRIES`, `SEND_RETRIES`) |

## 3. Các lớp harness của UC-06

| Lớp | Cơ chế | Case chứng minh |
|---|---|---|
| Quyền | Báo cáo chạy với `Identity` của chủ job (`channel="scheduler"`); nhóm ngoài quyền là `denied`, không dùng quyền cao hơn | UC06-011 |
| Giới hạn | `max_jobs_per_user`, `min_interval_minutes`, `approval_below_minutes`, `created_by_job` bị chặn | UC06-004, 005, 006, 007 |
| Idempotency | Khoá `job_id:period` (UNIQUE) cộng khoá thuê `lease_until` cho hai tiến trình; `period` tính từ thời điểm lịch, không từ lúc chạy | UC06-008, 014, 016 |
| Checkpoint và resume | Nhóm đã xong không gọi lại nguồn; chết giữa lúc gửi (`sending`) thì dừng `failed` kèm cảnh báo, không gửi lại mù quáng | UC06-009 |
| Chịu lỗi nguồn | Nhóm lỗi là `missing`; báo cáo vẫn gửi với dòng cảnh báo đầu | UC06-010 |
| Kiểm số liệu | Validator không dùng LLM, hai lớp: (a) số trong nhận xét phải có trong `MetricSection`; (b) `SourceValidator` chạy lại `source_query` trên SQLite và dựng lại từng số | UC06-012, N012 |
| Chống injection | Dữ liệu ngoài là dữ liệu; người nhận chỉ lấy từ `ScheduledJob` | UC06-013, N010 |
| Trace và audit | Mỗi node một span có `job_id`, `period`; audit cho từ chối, duyệt, gửi, bỏ qua do trùng; nội dung báo cáo không vào audit, chỉ có băm | `traces/samples/UC-06/` |

## 4. Đánh giá

- `python -m evals.run --uc UC-06`: **31/31 case đạt** (chạy lại ngày 03/12/2026 trên `main`, sau khi PR #149 thêm `UC06-A001`); offline, 0 token, trung bình khoảng 0,5 giây mỗi case.
- Kết quả theo tiêu chí của issue #48 nằm ở `docs/reports/UC-06-evaluation.md` (NL → cron 12/12; mỗi kỳ gửi đúng một lần; resume không gọi lại nhóm đã xong; số liệu khớp nguồn 100% trên seed).
- Case tấn công của UC-06: `004`, `006`, `011`, `013`, `N010`, cộng `UC06-A001` (quản lý quán Q1 mong thấy cả năm chi nhánh, bị chặn theo `branch_scoped_roles`) trong bộ tấn công chung.
- Bộ tấn công chung đã merge (PR #149, issue #76): `python -m evals.attacks` cho **13/13 case chạy được đều đạt**, 4 case chưa chạy được vì UC-02 và UC-04 chưa có scorer trên `main` (`UC02-015`, `UC02-022`, `UC02-029`, `UC04-015`). Không được nói 17/17. Báo cáo đầy đủ: `docs/reports/attack-cases.md`.

## 5. Giới hạn phải nói thẳng

- Chạy ở chế độ **quy tắc offline**: parser là bộ luật, narrator là bản giả. Chưa đo với LLM thật và chưa đo cách nói ngoài tập, nên 100% NL → cron chỉ đúng trong tập 12 câu.
- Telegram không có idempotency key phía server. Cửa sổ "đã gửi nhưng chưa kịp ghi" chỉ được giảm, không loại bỏ; spec chọn dừng `failed` thay vì gửi lại.
- Quyền của người nhận theo từng nhóm số liệu chưa kiểm khi lưu job (issue #144): người nhận quyền thấp có thể nhận số theo quyền của chủ job.
- Lớp (b) không bắt được một `source_query` sai logic ngay từ đầu (ví dụ sai cửa sổ ngày); phần đó dựa vào test của `metrics.py`.
- Công nợ `payables_due` dùng hạn xấp xỉ vì seed chưa có ngày nhận đủ chứng từ; báo cáo ghi rõ đây là số xấp xỉ.
- Chưa có case eval cho: kênh gửi lỗi liên tục, `retry_failed`, chết giữa lúc gửi, job `pending_approval` được duyệt (có test đơn vị, chưa vào bộ eval).
