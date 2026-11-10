# Quy chế hư cấu để kiểm thử

Nguồn máy đọc: `data/hr/policy.json`, phiên bản `gomoc-hr-fixture-v1`.
Đây là quy định giả lập của đồ án, không phải hướng dẫn pháp luật lao động.

- Đọc lịch ca thực tế của nhân viên trong khoảng xin nghỉ; ngày không có ca không trừ phép.
- Một ca đầy đủ bằng 1 ngày, buổi sáng hoặc chiều bằng 0.5 ngày. Chưa rõ phần ca phải hỏi lại.
- Phép năm cần đủ số dư theo từng năm; nghỉ không lương không trừ số dư phép năm.
- Kiểm số dư từng năm nếu khoảng nghỉ qua năm; không chuyển số dư giữa năm.
- Số dư thiếu hoặc tool lỗi: báo lỗi, không suy diễn. Ngày thiếu/không hợp lệ: needs_info.
- Số dư không đủ hoặc không có ca cần nghỉ: recommend_reject; đủ điều kiện: recommend_approve.
- Mọi kết quả đều là đề xuất, chưa cập nhật hồ sơ. Phê duyệt nằm ngoài skill.
- Dữ liệu thay đổi sau đề xuất phải review và duyệt lại trước khi ghi HR.
