---
doc_id: ops-03-ton-kho-va-dat-hang
title: Quy định quản lý tồn kho và đặt hàng
code: QĐ-OPS-03
department: ops
access_level: internal
effective_date: 2026-04-01
version: "1.1"
status: active
owner: emp_009
---

# Quy định quản lý tồn kho và đặt hàng (QĐ-OPS-03)

## Điều 1. Mức tồn tối thiểu

### 1.1 Bảng mức tồn tối thiểu tại mỗi quán

| SKU | Mức tối thiểu |
|---|---|
| coffee_beans_robusta | 15 kg |
| coffee_beans_arabica | 10 kg |
| milk_dongxanh_1l | 20 hộp |
| milk_thanhbinh_1l | 20 hộp |
| syrup_vanilla | 5 chai |
| syrup_caramel | 5 chai |
| paper_cup_medium | 200 cái |
| paper_cup_large | 200 cái |

## Điều 2. Yêu cầu chuyển hàng từ kho

### 2.1 Lập yêu cầu

Khi tồn dưới mức tối thiểu, quản lý quán tạo yêu cầu chuyển hàng từ kho Gò Vấp. Yêu cầu thường ở trạng thái chờ duyệt cho tới khi trưởng phòng Vận hành duyệt; ngoại lệ chuyển khẩn quy định tại Điều 2.2.

### 2.2 Chuyển khẩn, duyệt sau

Tồn quán từ 50% mức tối thiểu trở xuống là ngưỡng nguy hiểm. Hệ thống xác định theo tồn thực tế,
không theo lời khai của người tạo. Số lượng khẩn tối đa bằng mức tối thiểu; xin quá giới hạn này
phải đi luồng duyệt trước. Ví dụ mức tối thiểu 20: còn 10 được xin khẩn tối đa 20; còn 11 không khẩn.
Mỗi mặt hàng tại mỗi quán chỉ có một phiếu khẩn chưa nhận hoặc chưa huỷ.
Phiếu khẩn được soạn ngay nhưng vẫn chờ người duyệt độc lập, mang nhãn "Khẩn, duyệt sau".
Người tạo không tự duyệt; nếu trùng người duyệt thì giám đốc duyệt.

### 2.3 Giao nhận và tồn kho

Nhân viên hoặc quản lý kho Gò Vấp soạn hàng và chọn tài xế: chuyến chờ tài xế nhận, tồn chưa đổi.
Đúng tài xế được chọn xác nhận nhận hàng từ kho thì trừ tồn kho Gò Vấp trong giao dịch.
Tài xế báo đã giao, sau đó quản lý đúng quán xác nhận đã nhận thì cộng tồn quán theo số thực nhận.
Nhận thiếu bắt buộc có lý do và ghi nhận phần chênh để giải trình; không tự cộng đủ lượng yêu cầu.
Tài xế báo sai/thiếu trước khi nhận hoặc kho huỷ giao để đổi tài xế: chuyến về chờ soạn, tồn không đổi.
Bấm lặp không cộng/trừ tồn lần hai. Kho kiểm hàng đã giữ cho chuyến khác, không giao vượt tồn.

Từ chối phiếu khẩn trước khi tài xế nhận: huỷ chuyến. Từ chối sau khi tài xế nhận: vẫn giao và nhận,
không đảo tồn tự động, gắn cờ cần giải trình. Trạng thái duyệt và giao nhận được quản lý riêng.

### 2.4 Thời gian giao

Yêu cầu duyệt trước 10:00 được giao trong ngày. Sau 10:00 giao sáng hôm sau.

## Điều 3. Đặt hàng nhà cung cấp

### 3.1 Điều kiện

Kho Gò Vấp đặt hàng nhà cung cấp khi tồn kho tổng dưới 2 lần tổng mức tối thiểu của 5 quán.

### 3.2 Nhà cung cấp chỉ định

Hạt cà phê đặt từ Hợp tác xã Nông trại Cà phê Mộc Miên (MST 0000000002); sữa tươi từ Công ty Cổ phần Sữa Đồng Xanh (MST 0000000001) hoặc Công ty Cổ phần Sữa Tươi Thanh Bình (MST 0000000003); ly giấy từ Công ty TNHH Sản xuất Bao bì Sinh thái Xanh (MST 0000000004).

## Điều 4. Kiểm kê

### 4.1 Kỳ kiểm kê

Kiểm kê toàn bộ vào ngày cuối tháng. Hao hụt quá 3% giá trị nhập trong tháng thì quản lý quán giải trình.
