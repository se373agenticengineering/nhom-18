# Hồ sơ Cà phê Gỗ Mộc — dữ liệu hư cấu (#20)

Toàn bộ tổ chức, nhân vật và đối tác được dựng riêng cho bài tập. Nhân viên
sử dụng bí danh “Nhân vật”. Email dùng miền `.example`; không có số điện thoại,
tài khoản ngân hàng, mã số thuế hay Telegram ID thực.

## Sơ đồ tổ chức

- 35 nhân viên, 6 phòng ban: `hr`, `finance`, `ops`, `sales`, `marketing`, `cs`.
- Trụ sở `hq`, kho `kho_go_vap`, 5 quán `q1`, `q3`, `binh_thanh`, `phu_nhuan`,
  `thu_duc`. Chỉ có tên khu vực, không có địa chỉ doanh nghiệp thật.
- Giám đốc `emp_001` không có quản lý trực tiếp.
- Trưởng phòng HR `emp_002`, kế toán `emp_004`, kinh doanh `emp_006`, tiếp thị
  `emp_007`, CSKH `emp_008`, vận hành `emp_009` báo cáo giám đốc.
- Quản lý quán `emp_011/016/021/026/031` báo cáo trưởng vận hành.
  Nhân viên vận hành báo cáo quản lý quán; sales báo cáo trưởng sales.
- `employees.manager_id` biểu diễn quan hệ quản lý trực tiếp.
  `departments.manager_id` chỉ trưởng phòng. Marketing/CS chỉ có hồ sơ dữ liệu.

## Hợp đồng dữ liệu

JSON UTF-8, ID ổn định, tiền nguyên VND, số lượng theo `unit`, ngày ISO 8601.
Mốc dữ liệu: 2026-10-28.

| File | Nội dung |
|---|---|
| `company.json` | Công ty, cờ `fictional`, tiền tệ và mốc ngày |
| `branches.json`, `departments.json`, `employees.json` | 7 địa điểm, 6 phòng, 35 nhân viên |
| `items.json`, `products.json` | 6 nguyên liệu/vật tư, 3 đồ uống |
| `suppliers.json`, `customers.json` | 3 nhà cung cấp, 8 khách hàng |
| `stocks.json` | 36 số dư: 6 mã hàng × kho và 5 quán |
| `purchase_orders.json`, `purchase_order_lines.json` | 6 PO và dòng hàng |
| `goods_receipts.json`, `goods_receipt_lines.json` | 6 phiếu nhập liên kết PO |

Tồn kho là ảnh chụp số dư đầu kỳ sau nhập hàng, không phải tổng các phiếu trong
mẫu. Không cộng lại phiếu nhập khi seed. Sữa tươi Bình Thạnh có lượng 4 dưới
ngưỡng 20, hỗ trợ kịch bản tồn kho thấp.

## Nạp và kiểm tra

```sh
python scripts/seed.py
python -m pytest tests/test_company_seed.py
python scripts/seed.py --output var/demo
```

Seed tạo `hr.db`, `inventory.db`, `ledger.db`, `crm.db` trong `var/` (bị ignore).
Chạy lại thay thế bốn file này: chỉ dùng cho hệ thống giả lập. Toàn bộ JSON và
liên kết được kiểm tra trước khi ghi database. Các bảng tham chiếu được sao
chép vào ledger để kiểm khóa ngoại trong từng file; nguồn chuẩn vẫn là JSON.
Seed cùng nguồn cho cùng hash, chạy độc lập thư mục làm việc, không cần mạng.

`approvals.db`, lương, đơn nghỉ phép, lịch ca và chấm công thuộc task khác.
Seed trên main trước #20 là TODO. Khi tích hợp #16 cần giữ việc đọc JSON này,
đối chiếu schema với phần seed của #16, tránh thay bằng dữ liệu hard-code.
Không có nghiệp vụ chi tiền.

## Ánh xạ Telegram local

Sao chép `telegram_mapping.example.json` thành `telegram_mapping.local.json`.
Thay placeholder bằng Telegram user ID thử nghiệm, ánh xạ tới `employee_id`.
File local bị `.gitignore`; seed không đọc hoặc đưa Telegram ID vào SQLite.
Mẫu chỉ có placeholder, không dùng xác thực thật. Không commit file local,
`.env` hoặc token.
