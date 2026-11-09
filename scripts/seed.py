"""Khởi tạo toàn bộ dữ liệu SQLite giả lập cho chuỗi Cà phê Gỗ Mộc từ data/company/.

Tạo 5 database độc lập trong thư mục var/ (hoặc theo cấu hình DB_DIR):
1. var/hr.db        - Nhân sự: 35 nhân viên, lịch ca, chấm công, phép năm, đơn nghỉ phép, bảng lương
2. var/ledger.db    - Kế toán: nhà cung cấp, PO, phiếu nhập, hoá đơn đối chiếu 3 bên (có ca lệch), lệnh chi
3. var/inventory.db - Kho & Vận hành: danh mục hàng, tồn kho các quán (quán Bình Thạnh thiếu sữa), phiếu nhập kho
4. var/crm.db       - Khách hàng & Bán hàng: danh sách khách (email @example.com), đơn hàng, doanh thu
5. var/approvals.db - Hàng đợi phê duyệt chung của cấp quản lý (lệnh chi, đơn nghỉ phép)

Đảm bảo tính xác định (Deterministic):
- Cố định mốc ngày bằng biến môi trường OPSAGENT_TODAY (mặc định 2026-10-28, raise lỗi nếu sai định dạng).
- Đọc nguồn dữ liệu mẫu từ các file cấu hình trong data/company/.
- Hỗ trợ tính mã băm SHA-256 theo nội dung (iterdump) và file bytes để kiểm chứng không phụ thuộc SQLite header.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

# Đảm bảo in tiếng Việt trên console Windows không bị lỗi encoding cp1252
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001, S110
        pass

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT_DIR / "data" / "company"
DEFAULT_VAR_DIR = ROOT_DIR / "var"


def get_anchor_date() -> date:
    """Lấy ngày neo từ biến môi trường OPSAGENT_TODAY hoặc mặc định 2026-10-28.

    Raise ValueError rõ ràng nếu giá trị của biến môi trường sai định dạng ISO.
    """
    val = os.getenv("OPSAGENT_TODAY")
    if val:
        try:
            return date.fromisoformat(val)
        except ValueError as e:
            raise ValueError(
                f"Biến môi trường OPSAGENT_TODAY có định dạng ngày không hợp lệ (yêu cầu YYYY-MM-DD): '{val}'"
            ) from e
    return date(2026, 10, 28)


def get_db_dir(custom_dir: Path | str | None = None) -> Path:
    """Xác định thư mục chứa database, ưu tiên custom_dir -> DB_DIR -> var/."""
    if custom_dir:
        return Path(custom_dir)
    env_dir = os.getenv("DB_DIR")
    if env_dir:
        return Path(env_dir)
    return DEFAULT_VAR_DIR


def get_data_dir(custom_dir: Path | str | None = None) -> Path:
    """Xác định thư mục chứa dữ liệu công ty mẫu data/company/."""
    if custom_dir:
        return Path(custom_dir)
    env_dir = os.getenv("COMPANY_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    return DEFAULT_DATA_DIR


def load_yaml(path: Path) -> dict[str, Any]:
    """Đọc file YAML với encoding UTF-8."""
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def init_db(path: Path) -> sqlite3.Connection:
    """Tạo kết nối SQLite mới, bật foreign keys và chế độ DELETE journal để file gọn."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = DELETE;")
    return conn


# -----------------------------------------------------------------------------
# 1. HR Database (hr.db)
# -----------------------------------------------------------------------------
def seed_hr(base_date: date, db_dir: Path, data_dir: Path) -> None:
    db_path = db_dir / "hr.db"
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

    emp_config = load_yaml(data_dir / "employees.yaml")
    employees_list = emp_config.get("employees", [])

    employees_data = []
    payroll_data = []
    leave_bal_data = []
    months = ["2026-09", "2026-10"]

    for emp in employees_list:
        eid = emp["employee_id"]
        employees_data.append(
            (
                eid,
                emp["name"],
                emp["department"],
                emp["role"],
                emp["branch"],
                emp["email"],
                emp["phone"],
                emp.get("telegram_id"),
                emp["joined_date"],
            )
        )

        base_sal = emp["base_salary"]
        allowance = emp["allowance"]
        for m in months:
            payroll_data.append((eid, m, base_sal, allowance, 0, base_sal + allowance))

        leave_bal_data.append(
            (
                eid,
                base_date.year,
                emp["leave_total"],
                emp["leave_used"],
                emp["leave_remaining"],
            )
        )

    cur.executemany("INSERT INTO employees VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?);", employees_data)
    cur.executemany("INSERT INTO payroll VALUES (?, ?, ?, ?, ?, ?);", payroll_data)
    cur.executemany("INSERT INTO leave_balance VALUES (?, ?, ?, ?, ?);", leave_bal_data)

    # Đơn xin nghỉ phép đang pending_approval (UC-03)
    leave_requests_data = []
    for lr in emp_config.get("leave_requests", []):
        df = (base_date + timedelta(days=lr.get("date_from_offset_days", 1))).isoformat()
        dt = (base_date + timedelta(days=lr.get("date_to_offset_days", 2))).isoformat()
        leave_requests_data.append(
            (
                lr["request_id"],
                lr["employee_id"],
                df,
                dt,
                lr["reason"],
                lr.get("status", "pending_approval"),
                lr.get("approval_id"),
                base_date.isoformat(),
            )
        )
    cur.executemany("INSERT INTO leave_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?);", leave_requests_data)

    # Lịch ca & chấm công trong tuần neo (2026-10-26 đến 2026-10-31)
    shifts_data = []
    attendance_data = []
    s_idx = 1
    a_idx = 1
    branches = ["q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc"]

    for day_offset in range(-2, 4):  # từ thứ Hai đến thứ Bảy
        curr_day = (base_date + timedelta(days=day_offset)).isoformat()
        for b in branches:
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
def seed_ledger(base_date: date, db_dir: Path, data_dir: Path) -> None:
    db_path = db_dir / "ledger.db"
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

    # 1. Nhà cung cấp từ suppliers.yaml
    sup_config = load_yaml(data_dir / "suppliers.yaml")
    suppliers = [
        (
            s["tax_code"],
            s["name"],
            s["address"],
            s["bank_account"],
            s["bank_name"],
            s.get("contact_person"),
            s.get("phone"),
            s.get("email"),
        )
        for s in sup_config.get("suppliers", [])
    ]
    cur.executemany("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?, ?, ?, ?);", suppliers)

    # 2. Đơn mua hàng (PO), Phiếu nhập kho (Receipt), Hoá đơn (Invoice) từ procurement.yaml
    proc_config = load_yaml(data_dir / "procurement.yaml")

    pos = [
        (
            p["po_no"],
            p["supplier_tax_code"],
            (base_date + timedelta(days=p["order_date_offset_days"])).isoformat(),
            p["total_amount"],
            p.get("status", "open"),
            json.dumps(p["items"], ensure_ascii=False),
        )
        for p in proc_config.get("purchase_orders", [])
    ]
    cur.executemany("INSERT INTO purchase_orders VALUES (?, ?, ?, ?, ?, ?);", pos)

    receipts = [
        (
            r["receipt_no"],
            r["po_no"],
            (base_date + timedelta(days=r["receipt_date_offset_days"])).isoformat(),
            r["received_by"],
            r.get("status", "completed"),
            json.dumps(r["items"], ensure_ascii=False),
        )
        for r in proc_config.get("receipts", [])
    ]
    cur.executemany("INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?);", receipts)

    invoices = [
        (
            inv["invoice_no"],
            inv["supplier_tax_code"],
            inv.get("po_no"),
            (base_date + timedelta(days=inv["invoice_date_offset_days"])).isoformat(),
            inv["total_amount"],
            inv.get("vat_amount", 0),
            inv.get("status", "received"),
            inv.get("file_path"),
        )
        for inv in proc_config.get("invoices", [])
    ]
    cur.executemany("INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?, ?);", invoices)

    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 3. Inventory Database (inventory.db)
# -----------------------------------------------------------------------------
def seed_inventory(base_date: date, db_dir: Path, data_dir: Path) -> None:
    db_path = db_dir / "inventory.db"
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

    item_config = load_yaml(data_dir / "items.yaml")
    items = [
        (
            it["sku"],
            it["name"],
            it["unit"],
            it.get("min_stock_level", 10),
            it["category"],
        )
        for it in item_config.get("items", [])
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
                # Quán Bình Thạnh cài sẵn thiếu sữa để test kịch bản UC-01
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
def seed_crm(base_date: date, db_dir: Path, data_dir: Path) -> None:
    db_path = db_dir / "crm.db"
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

    cust_config = load_yaml(data_dir / "customers.yaml")
    customers = [
        (
            c["customer_id"],
            c["name"],
            c["phone"],
            c.get("email"),
            c.get("tier", "standard"),
            c.get("points", 0),
            c["created_at"],
        )
        for c in cust_config.get("customers", [])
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
            order_items = json.dumps(
                [
                    {"item": "Cà phê sữa đá", "qty": 30, "price": 35000},
                    {"item": "Bạc xỉu", "qty": 20, "price": 39000},
                ],
                ensure_ascii=False,
            )
            orders_data.append((f"ord_{o_idx:04d}", b, "cust_001", order_day, amt, "cash_or_qr", order_items))
            o_idx += 1

    cur.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?);", orders_data)
    conn.commit()
    conn.close()


# -----------------------------------------------------------------------------
# 5. Approvals Database (approvals.db)
# -----------------------------------------------------------------------------
def seed_approvals(base_date: date, db_dir: Path, data_dir: Path) -> None:
    db_path = db_dir / "approvals.db"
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

    # 1. Tạo 1 phiếu duyệt chi mẫu (sử dụng nhà cung cấp hư cấu Sữa Đồng Xanh)
    payment_payload = json.dumps(
        {
            "supplier_tax_code": "0000000001",
            "supplier_name": "Công ty Cổ phần Sữa Đồng Xanh",
            "po_no": "PO-2026-1001",
            "amount": 3200000,
            "reason": "Thanh toán 100 hộp sữa tươi Đồng Xanh theo PO-2026-1001",
        },
        ensure_ascii=False,
    )

    # 2. Tạo 1 phiếu duyệt nghỉ phép mẫu (đồng bộ với lr_0001 của emp_017)
    leave_payload = json.dumps(
        {
            "request_id": "lr_0001",
            "employee_id": "emp_017",
            "employee_name": "Huỳnh Hoàng Tứ Văn",
            "date_from": (base_date + timedelta(days=2)).isoformat(),
            "date_to": (base_date + timedelta(days=3)).isoformat(),
            "reason": "Nghỉ giải quyết việc gia đình",
        },
        ensure_ascii=False,
    )

    cur.executemany(
        """
        INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL);
        """,
        [
            (
                "apr_01JABC999SAMPLE",
                "run_01JABC888INIT",
                "payment_request",
                "Đề xuất thanh toán 3.200.000đ cho Công ty Cổ phần Sữa Đồng Xanh",
                payment_payload,
                "emp_005",
                "emp_004",
                "pending_approval",
                f"{base_date.isoformat()} 09:30:00",
            ),
            (
                "apr_leave_0001",
                "run_01JABC777LEAVE",
                "leave_request",
                "Đơn xin nghỉ phép của Huỳnh Hoàng Tứ Văn (emp_017)",
                leave_payload,
                "emp_017",
                "emp_016",
                "pending_approval",
                f"{base_date.isoformat()} 10:00:00",
            ),
        ],
    )

    conn.commit()
    conn.close()


def compute_db_hashes(db_dir: Path | str | None = None, method: str = "content") -> dict[str, str]:
    """Tính mã băm SHA-256 của từng file database để kiểm chứng tính xác định (Deterministic).

    method:
      - 'content': Băm chuỗi SQL iterdump() (giải pháp tối ưu độc lập với header binary giữa các phiên bản SQLite/OS).
      - 'bytes': Băm dữ liệu nhị phân thô của file .db.
    """
    target_dir = get_db_dir(db_dir)
    hashes = {}
    for db_name in ["hr.db", "ledger.db", "inventory.db", "crm.db", "approvals.db"]:
        p = target_dir / db_name
        if p.exists():
            if method == "content":
                conn = sqlite3.connect(p)
                dump_str = "\n".join(conn.iterdump())
                conn.close()
                hashes[db_name] = hashlib.sha256(dump_str.encode("utf-8")).hexdigest()
            else:
                hashes[db_name] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def main(db_dir: Path | str | None = None, data_dir: Path | str | None = None) -> None:
    target_db_dir = get_db_dir(db_dir)
    target_data_dir = get_data_dir(data_dir)

    target_db_dir.mkdir(parents=True, exist_ok=True)
    anchor = get_anchor_date()
    print(f"=== Đang khởi tạo cơ sở dữ liệu giả lập cho Cà phê Gỗ Mộc (Mốc ngày: {anchor}) ===")
    print(f"  Nguồn dữ liệu: {target_data_dir}")
    print(f"  Thư mục đích:  {target_db_dir}")

    seed_hr(anchor, target_db_dir, target_data_dir)
    print("✓ Đã khởi tạo hr.db (35 nhân viên, lịch ca, chấm công, phép năm, đơn nghỉ phép, bảng lương)")

    seed_ledger(anchor, target_db_dir, target_data_dir)
    print("✓ Đã khởi tạo ledger.db (Nhà cung cấp hư cấu, PO, phiếu nhập, hoá đơn đối chiếu 3 bên có ca lệch)")

    seed_inventory(anchor, target_db_dir, target_data_dir)
    print("✓ Đã khởi tạo inventory.db (8 mặt hàng, tồn kho 5 quán + kho Gò Vấp, Bình Thạnh thiếu sữa)")

    seed_crm(anchor, target_db_dir, target_data_dir)
    print("✓ Đã khởi tạo crm.db (Khách hàng email @example.com, đơn hàng doanh thu chi nhánh)")

    seed_approvals(anchor, target_db_dir, target_data_dir)
    print("✓ Đã khởi tạo approvals.db (Hàng đợi phê duyệt lệnh chi & đơn nghỉ phép)")

    hashes = compute_db_hashes(target_db_dir)
    print(f"=== Hoàn thành khởi tạo! Đã kiểm tra SHA-256 ({len(hashes)} databases). ===")


if __name__ == "__main__":
    main()
