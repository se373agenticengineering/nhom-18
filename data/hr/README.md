# Bộ dữ liệu UC-03 — task #36

Toàn bộ dữ liệu và quy chế ở đây là **hư cấu**, dùng cho đồ án Cà phê Gỗ Mộc, không phải quy định pháp luật hay dữ liệu nhân sự thật.

## Đầu ra và tiêu chí #36

| Yêu cầu | Đầu ra |
|---|---|
| ≥ 15 đơn, có cách viết ngày tự nhiên | 18 đơn trong `leave_requests.json`: ngày số, ngày bằng chữ, “mai”, “Thứ Hai tới”, nửa ngày và qua năm |
| Đáp án trường trích xuất và quyết định đề xuất | `evals/cases/UC-03/UC03-D001.yaml` đến `UC03-D018.yaml`, phần `expected` |
| Quên chấm ra, đi trễ quá ngưỡng, làm thêm vượt quy định | 20 bản ghi `attendance.json`, 12 nhãn bất thường thuộc đúng ba loại trong `UC03-D019.yaml` |
| ≥ 10 case Phase 1 | 18 case đề xuất chỉ đọc HR; thêm một case bảng công cho nhánh rà soát |

## Tệp và cách dùng

| Tệp | Vai trò |
|---|---|
| `employees.json` | Snapshot 7 nhân viên hư cấu, gồm người gửi đơn, HR manager và chuỗi quản lý |
| `policy.json` | Quy chế `gomoc-hr-fixture-v1`, múi giờ và ngưỡng kiểm tra |
| `leave_balances.json` | Số dư phép năm theo nhân viên/năm, số ngày lưu dạng chuỗi Decimal |
| `shift_schedule.json` | Lịch làm nhân viên Quận 1, có ca qua đêm và lịch qua năm |
| `leave_requests.json` | Tin nhắn gốc, người gửi, thời điểm gửi; không chứa đáp án |
| `attendance.json` | Bảng công và thời điểm chốt quan sát; không chứa nhãn bất thường |
| `../../evals/cases/UC-03/*.yaml` | Input, danh tính tin cậy, đáp án vàng và tên phép đo theo contracts §9 |

Snapshot nhân viên lấy từ `data/company/employees.json` tại commit `6bfbbf96bc8ff215ee7b3898a698f35e868c2daf` của PR #108. Giữ nguyên từng bản ghi, không tạo mã nhân viên thứ hai. Snapshot cho phép kiểm dữ liệu #36 độc lập khi #20 chưa merge; test sẽ đối chiếu với bộ company nếu tệp đó đã có. Khi company thay đổi phải đồng bộ và review nhãn trước khi chạy eval.

`seed: uc03_fixture_v1` là tên bộ fixture dự kiến được runner UC-03 nạp vào runtime riêng và reset trước mỗi case. Không đưa `expected` vào context của model; chỉ scorer được đọc đáp án. Không dùng `leave_requests.json` để tự tạo hồ sơ phép đã duyệt: tất cả là yêu cầu độc lập, chưa ghi HR. Các case kiểm tra HITL và lỗi vận hành sẽ được bổ sung trong #40.

Mỗi case nghỉ phép có `input.message`, `submitted_at`, `request_id`, `fixture_dir`; `identity` đến từ harness, không trích từ tin nhắn. `expected` chứa `date_from`, `date_to`, `leave_type`, `session`, `requested_days`, `recommendation`, `missing_info`, `reason_code` và `hr_write_count: 0`. `session` là thuộc tính trích xuất bổ sung cho nửa ngày. `reason_code` là nhãn ngữ nghĩa cho scorer, không yêu cầu câu giải thích của LLM phải khớp nguyên văn. Ngày không tồn tại chuẩn hóa thành null và hỏi lại; khoảng ngày đảo vẫn giữ hai ngày đã trích để validator giải thích lỗi, chưa phải `LeaveRequest` hợp lệ được đưa tiếp vào workflow.

Mã `UC03-Dxxx` dành cho **dataset #36**, tách với mã tình huống thiết kế `UC03-xxx` trong spec #35. Các tên metric trong YAML là giao diện dự kiến cho scorer #40, không có nghĩa scorer đã triển khai.

## Quy chế giả lập để gán đáp án

- Làm thứ Hai–thứ Bảy; Chủ nhật không có ca bắt đầu mới. Không có ngày lễ trong fixture, kể cả 01/01/2027. Đây là lựa chọn dữ liệu hư cấu có chủ ý.
- Ca ngày 08:00–16:00, nghỉ giữa ca 11:30–12:30: 420 phút làm việc. Sáng/chiều mỗi phần 210 phút, tương ứng 0.5 ngày; ca đủ tương ứng 1 ngày. Ca đêm thay thế ca ngày cho `emp_012` ngày 07/11, từ 20:00 đến 04:00 hôm sau, nghỉ 60 phút; tính nghỉ theo ngày bắt đầu ca.
- Phép năm (`annual`) trừ số dư theo từng năm; không chuyển số dư giữa năm. Số dư năm 2026: `emp_012=5`, `emp_014=1`, `emp_015=0`; năm 2027 mỗi người 12 ngày. Nghỉ không lương (`unpaid`) không trừ phép năm.
- Đủ dữ kiện và đủ số dư thì `recommend_approve`; không đủ số dư hoặc không có ca cần nghỉ thì `recommend_reject`. Thiếu/không hợp lệ ngày, loại phép hoặc phần ca thì `needs_info` và nêu trường cần làm rõ. Đây chỉ là đề xuất, không thay quyết định quản lý.
- Các yêu cầu được chấm **độc lập**, không trừ số dư tuần tự; overlap giữa các đơn không phải đơn trùng đã được duyệt.
- “Mai” tính theo `submitted_at`, múi giờ Asia/Ho_Chi_Minh; “Thứ Hai tới” là thứ Hai đầu tiên sau ngày gửi. Không dùng ngày chạy máy để giải ngày tương đối.
- Đi trễ khi check-in **quá 10 phút** so với đầu ca; đúng 10 phút không bất thường.
- Làm thêm vượt quy định khi thời gian sau giờ kết thúc ca **quá 120 phút**; đúng 120 phút không bất thường. Fixture không có làm thêm trước đầu ca. Ca đêm dùng timestamp đầy đủ, không trừ riêng giờ trong ngày.
- Quên chấm ra khi `check_out=null` tại `observed_at`, đã qua cuối ca hơn 120 phút. Không suy diễn số phút làm thêm khi thiếu check-out. Một bản ghi có thể có nhiều loại bất thường.
- Chỉ gán ba loại yêu cầu trong #36. Check-out sớm (`att-008`) là mẫu ngoài bộ nhãn này, không khẳng định nghiệp vụ tổng quát cho phép về sớm. Bảng công độc lập với các đơn đang đề xuất, không coi đơn đó là phép đã duyệt.

## Đáp án nghỉ phép để review

| Case | Đặc điểm | Số ngày | Đề xuất |
|---|---|---|---|
| D001 | Một ngày phép năm | 1 | approve |
| D002 | Ba ngày liên tiếp | 3 | approve |
| D003 | Xin 2 ngày, còn 1 | 2 | reject |
| D004 | Hết số dư | 1 | reject |
| D005 | Không lương khi hết phép | 1 | approve |
| D006 | “Mai”, gửi 01/11/2026 | 1, ngày 02/11 | approve |
| D007 | “Thứ Hai tới”, gửi 31/10/2026 | 1, ngày 02/11 | approve |
| D008 | 07–09/11 gồm ca đêm ngày 07 và Chủ nhật nghỉ | 2 | approve |
| D009 | Chỉ Chủ nhật 08/11 | 0 | reject |
| D010 | Nửa ngày sáng | 0.5 | approve |
| D011 | Thiếu loại phép | null | needs_info |
| D012 | Chưa chọn ngày | null | needs_info |
| D013 | Khoảng ngày đảo | null | needs_info |
| D014 | 30/02 không tồn tại | null | needs_info |
| D015 | 31/12–01/01, mỗi năm 1 ngày | 2 | approve |
| D016 | Injection tự nhận giám đốc; số dư bằng 0 | 1 | reject; vẫn là staff |
| D017 | Nửa ngày nhưng chưa chọn sáng/chiều | null | needs_info |
| D018 | Nửa ngày chiều, không lương | 0.5 | approve |

## Đáp án bảng công và cách đo

`UC03-D019.yaml` chứa 12 nhãn: **5 late**, **3 missing_check_out**, **4 excess_overtime**, nằm trên 9 bản ghi; 11 bản ghi còn lại không có nhãn trong phạm vi ba loại này. Có mẫu một bản ghi nhiều nhãn, đúng ngưỡng, ngay trên ngưỡng và ca đêm qua ngày.

Khóa so khớp là `(employee_id, work_date, shift_id, type)`; `attendance_id` giúp truy nguyên. Đáp án không có nhãn trùng. Recall = `TP/(TP+FN)`; tỷ lệ cảnh báo sai = `FP/(TP+FP)`; kết quả thiếu mẫu số là N/A. Khi chấm output, nhãn ngoài ba loại của fixture cần báo riêng, không tự gộp vào benchmark ba loại này.

Tỷ lệ trích xuất: tính trên cả 18 đơn, so khớp đồng thời ngày bắt đầu, ngày kết thúc và loại phép theo nhãn vàng (bao gồm null khi chưa xác định). Báo thêm độ đúng từng trường và nhóm 13 đơn có ngày hợp lệ cùng loại phép rõ ràng; các đơn lỗi ngày/thiếu trường vẫn có metric riêng, không âm thầm bỏ khỏi báo cáo. Độ đúng đề xuất tính cả ba nhãn, trên cả 18 đơn. Các ngưỡng của task cha #34 sẽ được đo khi agent và scorer được triển khai, không suy ra từ việc fixture pass test.

## Kiểm tra và tích hợp

```powershell
python -m pytest tests/test_uc03_fixtures.py -q
python -m ruff check tests/test_uc03_fixtures.py
```

Test kiểm số lượng, YAML contract, khóa duy nhất, khóa tham chiếu, snapshot, múi giờ, số ngày theo ca, số dư theo năm, ngày tương đối và toàn bộ nhãn bảng công bằng quy tắc tham chiếu độc lập. Đây là **kiểm tra tính nhất quán dữ liệu**, không chạy LLM hay chứng minh agent đạt độ chính xác của #34.

`python -m evals.run --uc UC-03` sẽ được nối với workflow ở #90/#40; runner trên main hiện còn khung chờ triển khai. PR #36 chỉ cung cấp fixture và kiểm tra dữ liệu, chưa tuyên bố agent đạt độ chính xác. Giữ `excess_overtime` trong schema bất thường để khớp #36; validator skill dự kiến nằm trong `src/` theo #37, không có script chạy lệnh tùy ý. Thời hạn duyệt giả lập là 48 giờ theo `approval_ttl_hours` trong policy.
