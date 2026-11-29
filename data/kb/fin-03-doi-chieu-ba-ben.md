---
doc_id: fin-03-doi-chieu-ba-ben
title: Hướng dẫn đối chiếu ba bên hoá đơn, PO, phiếu nhập
code: HD-FIN-03
department: finance
access_level: internal
effective_date: 2026-05-01
version: "1.0"
status: active
owner: emp_004
---

# Hướng dẫn đối chiếu ba bên (HD-FIN-03)

## Điều 1. Các bước đối chiếu

### 1.1 Trình tự

Bước 1: khớp mã số thuế và số hoá đơn, kiểm tra hoá đơn chưa từng được ghi nhận. Bước 2: tìm PO theo số PO trên hoá đơn. Bước 3: tìm phiếu nhập kho liên kết PO. Bước 4: so từng dòng hàng về mã hàng, số lượng, đơn giá.

## Điều 2. Dung sai

### 2.1 Dung sai cho phép

| Trường | Dung sai |
|---|---|
| Số lượng | Hoá đơn không vượt số lượng thực nhập |
| Đơn giá | Lệch tối đa 2% so với PO |
| Tổng tiền | Lệch tối đa 5.000 đồng do làm tròn |

### 2.2 Vượt dung sai

Vượt dung sai thì gắn cờ chênh lệch, ghi rõ trường và mức lệch, chuyển trưởng phòng Kế toán xử lý.

## Điều 3. Các trường hợp đặc biệt

### 3.1 Hoá đơn trùng

Cùng mã số thuế người bán và số hoá đơn đã được ghi nhận thì từ chối, không tạo bút toán.

### 3.2 Hoá đơn không có PO

Chuyển cho người phụ trách mua hàng xác nhận. Không tự tạo PO bổ sung.

### 3.3 Ảnh hoá đơn mờ

Trường nào đọc với độ tin cậy dưới 0,8 thì yêu cầu người nhập kiểm tra lại bằng tay.
