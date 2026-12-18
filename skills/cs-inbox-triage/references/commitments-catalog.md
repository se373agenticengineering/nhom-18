# CS Allowed Commitments Reference (UC-11)

Nguồn gốc dữ liệu chính thức nằm tại `data/cs/commitments.yaml`. Dưới đây là tóm tắt tham chiếu nhanh cho agent `cs`:

| Code | Phân loại | Trích dẫn bắt buộc | Ghi chú thẩm quyền & chuyển phòng |
|---|---|---|---|
| `exchange_free_item` | `complaint`, `refund_exchange` | `[cs-02-doi-tra-hoan-tien §1.1]` | Đổi món miễn phí trong 10 phút khi sai công thức / chất lượng |
| `replace_cracked_cup_and_check_batch` | `complaint`, `refund_exchange` | `[cs-02-doi-tra-hoan-tien §1.1]` | Bù ly mới + chuyển `ops` kiểm tra lô ly giấy |
| `gift_replacement_cup` | `complaint`, `refund_exchange` | `[cs-01-xu-ly-khieu-nai §3.1]` | Tặng 1 ly cùng giá trị tại quán |
| `cash_compensation_under_limit` | `complaint`, `refund_exchange` | `[cs-01-xu-ly-khieu-nai §3.1]` | Tiền mặt ≤ 500.000đ (trưởng phòng CSKH duyệt; > 500k cần Giám đốc) |
| `full_refund_late_or_unavailable` | `refund_exchange`, `complaint` | `[cs-02-doi-tra-hoan-tien §2.1]` | Hoàn 100% khi không làm được món hoặc trễ > 60 phút |
| `refund_timeline_3_workdays` | `refund_exchange`, `complaint` | `[cs-02-doi-tra-hoan-tien §2.2]` | Hoàn theo phương thức thanh toán ban đầu trong 3 ngày làm việc |
| `opening_hours_info` | `inquiry` | `[cs-02-doi-tra-hoan-tien §1.1]` | Mở cửa ngày thường 07:00–22:00 (ngừng nhận đơn 21:45) |
| `loyalty_tier_info` | `inquiry` | `[sales-02-khach-hang-than-thiet-2026 §1.1]` | Quy đổi điểm & ưu đãi hạng Kim cương năm 2026 |
| `wholesale_quote_handoff` | `wholesale` | `[sales-03-ban-hang-doanh-nghiep §1.1]` | Chuyển `sales`: 30–99 ly 5%, 100–299 ly 10%, ≥ 300 ly 15% cần trưởng phòng Kinh doanh duyệt |
| `wholesale_delivery_5km` | `wholesale` | `[sales-03-ban-hang-doanh-nghiep §2.1]` | Đơn > 100 ly đặt trước ≥ 24 giờ, giao miễn phí ≤ 5 km |
| `sla_response_2h_high` | `complaint` | `[cs-01-xu-ly-khieu-nai §2.1]` | Mức Cao phản hồi ≤ 2 giờ |
| `sla_response_24h_medium` | `complaint`, `inquiry`, `wholesale`, `refund_exchange` | `[cs-01-xu-ly-khieu-nai §2.1]` | Mức Trung bình phản hồi ≤ 24 giờ |
| `sla_response_3d_low` | `complaint`, `inquiry` | `[cs-01-xu-ly-khieu-nai §2.1]` | Mức Thấp phản hồi ≤ 3 ngày |
