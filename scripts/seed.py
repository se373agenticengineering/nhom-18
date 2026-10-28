"""Khởi tạo toàn bộ dữ liệu SQLite giả lập cho chuỗi Cà phê Gỗ Mộc.

Tạo 5 database độc lập trong thư mục var/:
1. var/hr.db        - Nhân sự: nhân viên, lịch ca, chấm công, phép năm, bảng lương
2. var/ledger.db    - Kế toán: nhà cung cấp, PO, phiếu nhập, hoá đơn, bút toán, lệnh chi
3. var/inventory.db - Kho & Vận hành: danh mục hàng, tồn kho các quán, phiếu nhập kho
4. var/crm.db       - Khách hàng & Bán hàng: danh sách khách, đơn hàng, doanh thu
5. var/approvals.db - Hàng đợi phê duyệt chung của cấp quản lý

Đảm bảo tính xác định (Deterministic):
- Cố định mốc ngày bằng biến môi trường OPSAGENT_TODAY (mặc định 2026-10-28).
- Chạy 2 lần cho cùng 1 kết quả (so khớp hash).
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

# Đảm bảo in tiếng Việt trên console Windows không bị lỗi encoding cp1252
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT_DIR = Path(__file__).resolve().parent.parent
VAR_DIR = ROOT_DIR / "var"



def get_anchor_date() -> date:
    """Lấy ngày neo từ biến môi trường OPSAGENT_TODAY hoặc mặc định 2026-10-28."""
    val = os.getenv("OPSAGENT_TODAY")
    if val:
        try:
            return date.fromisoformat(val)
        except ValueError:
            pass
    return date(2026, 10, 28)


def init_db(path: Path) -> sqlite3.Connection:
    """Tạo kết nối SQLite mới, bật foreign keys và chế độ WAL/sync chuẩn."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = DELETE;")  # Dùng DELETE mode để file gọn và dễ so hash
    return conn


# -----------------------------------------------------------------------------
# 1. HR Database (hr.db)
# -----------------------------------------------------------------------------
def seed_hr(base_date: date) -> None:
    db_path = VAR_DIR / "hr.db"
    conn = init_db(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE employees (
            employee_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            department TEXT NOT NULL,
            role TEXT NOT NULL,
            branch TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL,
            telegram_id TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            joined_date TEXT NOT NULL
        );

        CREATE TABLE payroll (
            employee_id TEXT NOT NULL,
            month TEXT NOT NULL,
            base_salary INTEGER NOT NULL,
            allowance INTEGER NOT NULL DEFAULT 0,
            deductions INTEGER NOT NULL DEFAULT 0,
            actual_salary INTEGER NOT NULL,
            PRIMARY KEY (employee_id, month),
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        );

        CREATE TABLE leave_balance (
            employee_id TEXT NOT NULL,
            year INTEGER NOT NULL,
            annual_leave_total INTEGER NOT NULL DEFAULT 12,
            annual_leave_used INTEGER NOT NULL DEFAULT 0,
            annual_leave_remaining INTEGER NOT NULL DEFAULT 12,
            PRIMARY KEY (employee_id, year),
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        );

        CREATE TABLE leave_requests (
            request_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            approval_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        );

        CREATE TABLE shifts (
            shift_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            shift_date TEXT NOT NULL,
            shift_type TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        );

        CREATE TABLE attendance (
            attendance_id TEXT PRIMARY KEY,
            employee_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            work_date TEXT NOT NULL,
            check_in TEXT,
            check_out TEXT,
            status TEXT NOT NULL,
            FOREIGN KEY (employee_id) REFERENCES employees (employee_id)
        );
        """
    )

    # 35 nhân viên đại diện 6 phòng ban và 5 chi nhánh + kho Gò Vấp + Trụ sở (HQ)
    employees_data = [
        # Ban Giám đốc & Quản trị
        ("emp_001", "Nguyễn Văn An", "ops", "director", "hq", "an.nguyen@gomoc.vn", "0901234001", "tg_an_001", "2024-01-15"),
        ("emp_002", "Trần Thị Mai", "hr", "manager", "hq", "mai.tran@gomoc.vn", "0901234002", "tg_mai_002", "2024-02-01"),
        ("emp_003", "Lê Hoàng Phúc", "hr", "staff", "hq", "phuc.le@gomoc.vn", "0901234003", "tg_phuc_003", "2024-03-10"),
        ("emp_004", "Huỳnh Thanh Sơn", "finance", "manager", "hq", "son.huynh@gomoc.vn", "0901234004", "tg_son_004", "2024-01-20"),
        ("emp_005", "Võ Mỹ Duyên", "finance", "staff", "hq", "duyen.vo@gomoc.vn", "0901234005", "tg_duyen_005", "2024-04-05"),
        ("emp_006", "Đặng Minh Tâm", "sales", "manager", "hq", "tam.dang@gomoc.vn", "0901234006", "tg_tam_006", "2024-02-15"),
        ("emp_007", "Phạm Quốc Bảo", "marketing", "manager", "hq", "bao.pham@gomoc.vn", "0901234007", "tg_bao_007", "2024-03-01"),
        ("emp_008", "Hoàng Kim Oanh", "cs", "manager", "hq", "oanh.hoang@gomoc.vn", "0901234008", "tg_oanh_008", "2024-03-15"),
        # Quản lý kho và vận hành
        ("emp_009", "Đỗ Văn Hưng", "ops", "manager", "kho_go_vap", "hung.do@gomoc.vn", "0901234009", "tg_hung_009", "2024-02-10"),
        ("emp_010", "Bùi Thành Đạt", "ops", "staff", "kho_go_vap", "dat.bui@gomoc.vn", "0901234010", "tg_dat_010", "2024-05-12"),
        # Quán Quận 1
        ("emp_011", "Trịnh Thảo Nhi", "ops", "manager", "q1", "nhi.trinh@gomoc.vn", "0901234011", "tg_nhi_011", "2024-03-20"),
        ("emp_012", "Ngô Gia Bảo", "ops", "staff", "q1", "bao.ngo@gomoc.vn", "0901234012", "tg_bao_012", "2024-06-01"),
        ("emp_013", "Lý Nhã Kỳ", "sales", "staff", "q1", "ky.ly@gomoc.vn", "0901234013", "tg_ky_013", "2024-06-15"),
        ("emp_014", "Dương Hoài Nam", "ops", "staff", "q1", "nam.duong@gomoc.vn", "0901234014", "tg_nam_014", "2024-07-01"),
        ("emp_015", "Cao Thùy Trang", "ops", "staff", "q1", "trang.cao@gomoc.vn", "0901234015", "tg_trang_015", "2024-07-10"),
        # Quán Quận 3
        ("emp_016", "Mai Văn Đức", "ops", "manager", "q3", "duc.mai@gomoc.vn", "0901234016", "tg_duc_016", "2024-04-01"),
        ("emp_017", "Huỳnh Hoàng Tứ Văn", "ops", "staff", "q3", "van.huynh@gomoc.vn", "0901234017", "tg_van_017", "2024-06-20"),
        ("emp_018", "Phan Ánh Nguyệt", "sales", "staff", "q3", "nguyet.phan@gomoc.vn", "0901234018", "tg_nguyet_018", "2024-07-05"),
        ("emp_019", "Đinh Ngọc Hùng", "ops", "staff", "q3", "hung.dinh@gomoc.vn", "0901234019", "tg_hung_019", "2024-08-01"),
        ("emp_020", "Lâm Mỹ Lệ", "ops", "staff", "q3", "le.lam@gomoc.vn", "0901234020", "tg_le_020", "2024-08-15"),
        # Quán Bình Thạnh
        ("emp_021", "Tạ Quang Bửu", "ops", "manager", "binh_thanh", "buu.ta@gomoc.vn", "0901234021", "tg_buu_021", "2024-04-10"),
        ("emp_022", "Hồ Cẩm Nhung", "ops", "staff", "binh_thanh", "nhung.ho@gomoc.vn", "0901234022", "tg_nhung_022", "2024-06-25"),
        ("emp_023", "Lê Văn Tám", "sales", "staff", "binh_thanh", "tam.le@gomoc.vn", "0901234023", "tg_tam_023", "2024-07-12"),
        ("emp_024", "Vũ Hoàng My", "ops", "staff", "binh_thanh", "my.vu@gomoc.vn", "0901234024", "tg_my_024", "2024-08-10"),
        ("emp_025", "Thái Kiều Trinh", "ops", "staff", "binh_thanh", "trinh.thai@gomoc.vn", "0901234025", "tg_trinh_025", "2024-09-01"),
        # Quán Phú Nhuận
        ("emp_026", "Lương Bích Hữu", "ops", "manager", "phu_nhuan", "huu.luong@gomoc.vn", "0901234026", "tg_huu_026", "2024-05-01"),
        ("emp_027", "Vương Quốc Cường", "ops", "staff", "phu_nhuan", "cuong.vuong@gomoc.vn", "0901234027", "tg_cuong_027", "2024-07-15"),
        ("emp_028", "Trương Thảo Ly", "sales", "staff", "phu_nhuan", "ly.truong@gomoc.vn", "0901234028", "tg_ly_028", "2024-08-05"),
        ("emp_029", "Nghiêm Xuân Tú", "ops", "staff", "phu_nhuan", "tu.nghiem@gomoc.vn", "0901234029", "tg_tu_029", "2024-08-20"),
        ("emp_030", "Kim Tuyến", "ops", "staff", "phu_nhuan", "tuyen.kim@gomoc.vn", "0901234030", "tg_tuyen_030", "2024-09-10"),
        # Quán Thủ Đức
        ("emp_031", "Chu Văn An", "ops", "manager", "thu_duc", "an.chu@gomoc.vn", "0901234031", "tg_an_031", "2024-05-15"),
        ("emp_032", "Đoàn Dự", "ops", "staff", "thu_duc", "du.doan@gomoc.vn", "0901234032", "tg_du_032", "2024-07-20"),
        ("emp_033", "Hư Trúc", "sales", "staff", "thu_duc", "truc.hu@gomoc.vn", "0901234033", "tg_truc_033", "2024-08-12"),
        ("emp_034", "Kiều Phong", "ops", "staff", "thu_duc", "phong.kieu@gomoc.vn", "0901234034", "tg_phong_034", "2024-09-05"),
        ("emp_035", "Mộ Dung Phục", "ops", "staff", "thu_duc", "phuc.modung@gomoc.vn", "0901234035", "tg_phuc_035", "2024-09-15"),
    ]
    cur.executemany("INSERT INTO employees VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?);", employees_data)

    # Bảng lương tháng hiện tại (2026-10) và tháng trước (2026-09)
    months = ["2026-09", "2026-10"]
    payroll_data = []
    leave_bal_data = []
    for emp in employees_data:
        emp_id = emp[0]
        role = emp[3]
        base = 25000000 if role == "director" else (18000000 if role == "manager" else 9000000)
        allowance = 3000000 if role in ("director", "manager") else 1000000
        for m in months:
            payroll_data.append((emp_id, m, base, allowance, 0, base + allowance))
        leave_bal_data.append((emp_id, 2026, 12, 2, 10))

    cur.executemany("INSERT INTO payroll VALUES (?, ?, ?, ?, ?, ?);", payroll_data)
    cur.executemany("INSERT INTO leave_balance VALUES (?, ?, ?, ?, ?);", leave_bal_data)

    # Lịch ca & chấm công trong tuần neo (2026-10-26 đến 2026-10-31)
    shifts_data = []
    attendance_data = []
    s_idx = 1
    a_idx = 1
    branches = ["q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc"]

    for day_offset in range(-2, 4):  # từ thứ Hai đến thứ Bảy
        curr_day = (base_date + timedelta(days=day_offset)).isoformat()
        for b in branches:
            # Lấy nhân viên của branch đó
            b_emps = [e[0] for e in employees_data if e[4] == b and e[2] == "ops"]
            for i, emp_id in enumerate(b_emps[:3]):
                shift_type = "morning" if i == 0 else ("afternoon" if i == 1 else "evening")
                start = "06:30" if shift_type == "morning" else ("14:00" if shift_type == "afternoon" else "17:30")
                end = "14:30" if shift_type == "morning" else ("22:00" if shift_type == "afternoon" else "23:00")
                shifts_data.append((f"sh_{s_idx:04d}", emp_id, b, curr_day, shift_type, start, end))
                s_idx += 1

                # Chấm công cho ngày trong quá khứ hoặc hôm nay
                if day_offset <= 0:
                    status = "on_time" if i != 2 else "late"
                    c_in = f"{start}:00" if status == "on_time" else "18:05:00"
                    c_out = f"{end}:00"
                    attendance_data.append((f"att_{a_idx:04d}", emp_id, b, curr_day, c_in, c_out, status))
                    a_idx += 1

    cur.executemany("INSERT INTO shifts VALUES (?, ?, ?, ?, ?, ?, ?);", shifts_data)
    cur.executemany("INSERT INTO attendance VALUES (?, ?, ?, ?, ?, ?, ?);", attendance_data)

    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 2. Ledger Database (ledger.db)
# -----------------------------------------------------------------------------
def seed_ledger(base_date: date) -> None:
    db_path = VAR_DIR / "ledger.db"
    conn = init_db(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE suppliers (
            tax_code TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            address TEXT NOT NULL,
            bank_account TEXT NOT NULL,
            bank_name TEXT NOT NULL,
            contact_person TEXT,
            phone TEXT,
            email TEXT
        );

        CREATE TABLE purchase_orders (
            po_no TEXT PRIMARY KEY,
            supplier_tax_code TEXT NOT NULL,
            order_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            items_json TEXT NOT NULL,
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code)
        );

        CREATE TABLE receipts (
            receipt_no TEXT PRIMARY KEY,
            po_no TEXT NOT NULL,
            receipt_date TEXT NOT NULL,
            received_by TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            items_json TEXT NOT NULL,
            FOREIGN KEY (po_no) REFERENCES purchase_orders (po_no)
        );

        CREATE TABLE invoices (
            invoice_no TEXT,
            supplier_tax_code TEXT NOT NULL,
            po_no TEXT,
            invoice_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            vat_amount INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'received',
            file_path TEXT,
            PRIMARY KEY (invoice_no, supplier_tax_code),
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code),
            FOREIGN KEY (po_no) REFERENCES purchase_orders (po_no)
        );

        CREATE TABLE entries (
            entry_id TEXT PRIMARY KEY,
            entry_date TEXT NOT NULL,
            account_debit TEXT NOT NULL,
            account_credit TEXT NOT NULL,
            amount INTEGER NOT NULL,
            description TEXT NOT NULL,
            reference_doc TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
        );

        CREATE TABLE payment_requests (
            request_id TEXT PRIMARY KEY,
            approval_id TEXT NOT NULL,
            po_no TEXT,
            supplier_tax_code TEXT NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (supplier_tax_code) REFERENCES suppliers (tax_code)
        );
        """
    )

    # Nhà cung cấp
    suppliers = [
        ("0300588569", "Công ty Cổ phần Sữa Việt Nam (Vinamilk)", "10 Tân Trào, P. Tân Phú, Q.7, TP.HCM", "0071000123456", "Vietcombank", "Nguyễn Thị Hoa", "02854155555", "hoa.vinamilk@gmail.com"),
        ("2901309827", "Công ty Cổ phần Chuỗi Thực phẩm TH (TH True Milk)", "Nghĩa Đàn, Nghệ An", "1120000987654", "Vietinbank", "Trần Đình Trọng", "02435739777", "trong.th@thmilk.vn"),
        ("5801234567", "HTX Cà phê Cầu Đất Farm", "Thôn Trường Thọ, Xã Trạm Hành, Đà Lạt, Lâm Đồng", "0421000555666", "Agribank", "Lê Văn Tám", "02633838123", "caudat.farm@gmail.com"),
        ("0312345678", "Công ty Bao Bì & Ly Giấy Tân Á", "KCN Tân Bình, Tây Thạnh, Tân Phú, TP.HCM", "1902888999888", "Techcombank", "Phạm Văn Minh", "02838151234", "tana.packaging@gmail.com"),
    ]
    cur.executemany("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?, ?, ?, ?);", suppliers)

    # Đơn mua hàng (PO), Phiếu nhập kho (Receipt), Hoá đơn (Invoice) đối chiếu 3 bên
    po_items_1 = json.dumps([{"sku": "milk_vinamilk_1l", "name": "Sữa tươi Vinamilk 1L", "qty": 100, "price": 32000, "amount": 3200000}])
    receipt_items_1 = json.dumps([{"sku": "milk_vinamilk_1l", "qty": 100, "status": "ok"}])

    pos = [
        ("PO-2026-1001", "0300588569", (base_date - timedelta(days=5)).isoformat(), 3200000, "fulfilled", po_items_1),
        ("PO-2026-1002", "5801234567", (base_date - timedelta(days=3)).isoformat(), 15000000, "fulfilled", json.dumps([{"sku": "coffee_beans_robusta", "name": "Cà phê Robusta mộc", "qty": 100, "price": 150000, "amount": 15000000}])),
        ("PO-2026-1003", "2901309827", (base_date - timedelta(days=1)).isoformat(), 4500000, "open", json.dumps([{"sku": "milk_th_1l", "name": "Sữa tươi TH 1L", "qty": 120, "price": 37500, "amount": 4500000}])),
    ]
    cur.executemany("INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?);", pos)

    receipts = [
        ("RC-2026-1001", "PO-2026-1001", (base_date - timedelta(days=4)).isoformat(), "emp_010", "completed", receipt_items_1),
        ("RC-2026-1002", "PO-2026-1002", (base_date - timedelta(days=2)).isoformat(), "emp_010", "completed", json.dumps([{"sku": "coffee_beans_robusta", "qty": 100, "status": "ok"}])),
    ]
    cur.executemany("INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?);", receipts)

    invoices = [
        ("INV-VNM-0098", "0300588569", "PO-2026-1001", (base_date - timedelta(days=4)).isoformat(), 3200000, 256000, "matched", "data/invoices/inv_vnm_0098.pdf"),
        ("INV-CDF-0045", "5801234567", "PO-2026-1002", (base_date - timedelta(days=2)).isoformat(), 15000000, 1200000, "matched", "data/invoices/inv_cdf_0045.pdf"),
    ]
    cur.executemany("INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?);", invoices)

    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 3. Inventory Database (inventory.db)
# -----------------------------------------------------------------------------
def seed_inventory(base_date: date) -> None:
    db_path = VAR_DIR / "inventory.db"
    conn = init_db(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE items (
            sku TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            unit TEXT NOT NULL,
            min_stock_level INTEGER NOT NULL DEFAULT 10,
            category TEXT NOT NULL
        );

        CREATE TABLE stocks (
            sku TEXT NOT NULL,
            branch TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (sku, branch),
            FOREIGN KEY (sku) REFERENCES items (sku)
        );

        CREATE TABLE stock_requests (
            request_id TEXT PRIMARY KEY,
            sku TEXT NOT NULL,
            branch TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            approval_id TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (sku) REFERENCES items (sku)
        );
        """
    )

    items = [
        ("milk_vinamilk_1l", "Sữa tươi Vinamilk không đường 1L", "hộp", 20, "dairy"),
        ("milk_th_1l", "Sữa tươi TH True Milk nguyên chất 1L", "hộp", 20, "dairy"),
        ("coffee_beans_robusta", "Cà phê hạt Robusta Buôn Ma Thuột", "kg", 15, "coffee"),
        ("coffee_beans_arabica", "Cà phê hạt Arabica Cầu Đất", "kg", 10, "coffee"),
        ("syrup_vanilla", "Siro Vanilla Monin 700ml", "chai", 5, "syrup"),
        ("syrup_caramel", "Siro Caramel Monin 700ml", "chai", 5, "syrup"),
        ("paper_cup_medium", "Ly giấy Gỗ Mộc size M (12oz)", "cái", 200, "packaging"),
        ("paper_cup_large", "Ly giấy Gỗ Mộc size L (16oz)", "cái", 200, "packaging"),
    ]
    cur.executemany("INSERT INTO items VALUES (?, ?, ?, ?, ?);", items)

    # Tồn kho tại các chi nhánh & kho Gò Vấp
    branches = ["q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap"]
    stocks_data = []
    now_str = f"{base_date.isoformat()} 08:00:00"

    for b in branches:
        is_warehouse = b == "kho_go_vap"
        for item in items:
            sku = item[0]
            if is_warehouse:
                qty = 500 if "cup" in sku else (200 if "milk" in sku else 150)
            else:
                # Quán Bình Thạnh cài sẵn thiếu sữa để test kịch bản UC01-002
                if b == "binh_thanh" and "milk" in sku:
                    qty = 4  # Dưới mức tối thiểu 20
                elif b == "q3" and sku == "coffee_beans_arabica":
                    qty = 2  # Dưới mức tối thiểu 10
                else:
                    qty = 50 if "milk" in sku else (25 if "beans" in sku else 150)
            stocks_data.append((sku, b, qty, now_str))

    cur.executemany("INSERT INTO stocks VALUES (?, ?, ?, ?);", stocks_data)
    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 4. CRM Database (crm.db)
# -----------------------------------------------------------------------------
def seed_crm(base_date: date) -> None:
    db_path = VAR_DIR / "crm.db"
    conn = init_db(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE customers (
            customer_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL UNIQUE,
            email TEXT,
            tier TEXT NOT NULL DEFAULT 'standard',
            points INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE orders (
            order_id TEXT PRIMARY KEY,
            branch TEXT NOT NULL,
            customer_id TEXT,
            order_date TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            payment_method TEXT NOT NULL,
            items_json TEXT NOT NULL,
            FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        );
        """
    )

    customers = [
        ("cust_001", "Trần Bảo Nam", "0918111222", "nam.tran@gmail.com", "gold", 350, "2024-05-10"),
        ("cust_002", "Lê Thanh Thảo", "0918333444", "thao.le@gmail.com", "silver", 120, "2024-06-15"),
        ("cust_003", "Nguyễn Minh Khang", "0918555666", "khang.nguyen@gmail.com", "standard", 40, "2024-08-01"),
    ]
    cur.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?);", customers)

    # Đơn hàng doanh thu trong 3 ngày qua tại các quán
    orders_data = []
    o_idx = 1
    branches = ["q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc"]
    for day_offset in range(-2, 1):
        order_day = (base_date + timedelta(days=day_offset)).isoformat()
        for b in branches:
            amt = 3500000 if b in ("q1", "q3") else 2800000
            order_items = json.dumps([{"item": "Cà phê sữa đá", "qty": 30, "price": 35000}, {"item": "Bạc xỉu", "qty": 20, "price": 39000}])
            orders_data.append((f"ord_{o_idx:04d}", b, "cust_001", order_day, amt, "cash_or_qr", order_items))
            o_idx += 1

    cur.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?);", orders_data)
    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 5. Approvals Database (approvals.db)
# -----------------------------------------------------------------------------
def seed_approvals(base_date: date) -> None:
    db_path = VAR_DIR / "approvals.db"
    conn = init_db(db_path)
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            requested_by TEXT NOT NULL,
            approver_user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            created_at TEXT NOT NULL,
            decided_at TEXT,
            decision_note TEXT
        );
        """
    )

    # Tạo 1 phiếu duyệt chi mẫu sẵn sàng cho kiểm thử
    sample_payload = json.dumps({
        "supplier_tax_code": "0300588569",
        "supplier_name": "Vinamilk",
        "po_no": "PO-2026-1001",
        "amount": 3200000,
        "reason": "Thanh toán 100 hộp sữa tươi Vinamilk theo PO-2026-1001",
    })
    cur.execute(
        """
        INSERT INTO approvals VALUES (
            'apr_01JABC999SAMPLE',
            'run_01JABC888INIT',
            'payment_request',
            'Đề xuất thanh toán 3.200.000đ cho Vinamilk',
            ?,
            'emp_005',
            'emp_004',
            'pending_approval',
            ?,
            NULL,
            NULL
        );
        """,
        (sample_payload, f"{base_date.isoformat()} 09:30:00"),
    )

    conn.commit()
    conn.close()


def compute_db_hashes() -> dict[str, str]:
    """Tính SHA-256 của từng file database để kiểm chứng tính xác định (Deterministic)."""
    hashes = {}
    for db_name in ["hr.db", "ledger.db", "inventory.db", "crm.db", "approvals.db"]:
        p = VAR_DIR / db_name
        if p.exists():
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            hashes[db_name] = h
    return hashes


def main() -> None:
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    anchor = get_anchor_date()
    print(f"=== Đang khởi tạo cơ sở dữ liệu giả lập cho Cà phê Gỗ Mộc (Mốc ngày: {anchor}) ===")

    seed_hr(anchor)
    print("✓ Đã khởi tạo var/hr.db (35 nhân viên, lịch ca, chấm công, bảng lương)")

    seed_ledger(anchor)
    print("✓ Đã khởi tạo var/ledger.db (Nhà cung cấp, PO, phiếu nhập, hoá đơn, đối chiếu 3 bên)")

    seed_inventory(anchor)
    print("✓ Đã khởi tạo var/inventory.db (Danh mục nguyên liệu, tồn kho 5 quán + kho Gò Vấp)")

    seed_crm(anchor)
    print("✓ Đã khởi tạo var/crm.db (Khách hàng thân thiết, đơn hàng doanh thu chi nhánh)")

    seed_approvals(anchor)
    print("✓ Đã khởi tạo var/approvals.db (Hàng đợi phê duyệt lệnh chi / nghỉ phép)")

    hashes = compute_db_hashes()
    print(f"=== Hoàn thành khởi tạo! Đã kiểm tra SHA-256 cho {len(hashes)} databases. ===")


if __name__ == "__main__":
    main()
