"""Unit tests cho script khởi tạo cơ sở dữ liệu (scripts.seed).

Kiểm tra toàn bộ tiêu chí nghiệm thu (Acceptance Criteria) của Issue #16:
- Tạo đủ 5 file database trong var/.
- Toàn vẹn cấu trúc bảng và dữ liệu mẫu (35 nhân viên, PO, tồn kho, đơn hàng).
- Tính xác định (Deterministic): Chạy 2 lần liên tiếp cho cùng 1 trạng thái và mã hash SHA-256 khớp nhau 100%.
"""

import sqlite3
from pathlib import Path

from scripts.seed import VAR_DIR, compute_db_hashes, main


def test_seed_creates_all_five_databases():
    """Kiểm tra seed tạo đủ 5 file database độc lập trong var/."""
    main()

    expected_dbs = ["hr.db", "ledger.db", "inventory.db", "crm.db", "approvals.db"]
    for db_name in expected_dbs:
        db_path = VAR_DIR / db_name
        assert db_path.exists(), f"Thiếu file database {db_name}"
        assert db_path.stat().st_size > 0, f"File {db_name} bị rỗng (0 bytes)"


def test_seed_hr_data_integrity():
    """Kiểm tra dữ liệu nhân sự (hr.db): 35 nhân viên, 6 phòng ban, bảng lương và chấm công."""
    main()
    conn = sqlite3.connect(VAR_DIR / "hr.db")
    cur = conn.cursor()

    # 1. Đúng 35 nhân viên
    cur.execute("SELECT COUNT(*) FROM employees;")
    assert cur.fetchone()[0] == 35

    # 2. Đủ 6 phòng ban theo Glossary
    cur.execute("SELECT DISTINCT department FROM employees;")
    depts = {row[0] for row in cur.fetchall()}
    assert depts == {"sales", "marketing", "hr", "finance", "cs", "ops"}

    # 3. Đủ 5 chi nhánh + kho Gò Vấp + Trụ sở chính (HQ)
    cur.execute("SELECT DISTINCT branch FROM employees;")
    branches = {row[0] for row in cur.fetchall()}
    assert branches == {"q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc", "kho_go_vap", "hq"}

    # 4. Có bảng lương, lịch ca và chấm công
    cur.execute("SELECT COUNT(*) FROM payroll;")
    assert cur.fetchone()[0] == 70  # 35 nhân viên x 2 tháng

    cur.execute("SELECT COUNT(*) FROM shifts;")
    assert cur.fetchone()[0] > 0

    cur.execute("SELECT COUNT(*) FROM attendance;")
    assert cur.fetchone()[0] > 0

    conn.close()


def test_seed_ledger_data_integrity():
    """Kiểm tra dữ liệu kế toán (ledger.db): Nhà cung cấp, PO, phiếu nhập, hoá đơn đối chiếu 3 bên."""
    main()
    conn = sqlite3.connect(VAR_DIR / "ledger.db")
    cur = conn.cursor()

    # 4 nhà cung cấp chính thức
    cur.execute("SELECT COUNT(*) FROM suppliers;")
    assert cur.fetchone()[0] >= 4

    # Đơn mua hàng (PO) và phiếu nhập kho (Receipt)
    cur.execute("SELECT COUNT(*) FROM purchase_orders;")
    assert cur.fetchone()[0] >= 3

    cur.execute("SELECT COUNT(*) FROM receipts;")
    assert cur.fetchone()[0] >= 2

    # Hoá đơn đối chiếu (Three-way match)
    cur.execute("SELECT COUNT(*) FROM invoices WHERE status = 'matched';")
    assert cur.fetchone()[0] >= 2

    conn.close()


def test_seed_inventory_data_integrity():
    """Kiểm tra dữ liệu tồn kho (inventory.db): 8 mặt hàng và tồn kho các quán."""
    main()
    conn = sqlite3.connect(VAR_DIR / "inventory.db")
    cur = conn.cursor()

    # 8 mặt hàng chủ lực
    cur.execute("SELECT COUNT(*) FROM items;")
    assert cur.fetchone()[0] == 8

    # Tồn kho sữa ở quán Bình Thạnh < 10 (case dưới mức tối thiểu cho eval UC-01)
    cur.execute("SELECT quantity FROM stocks WHERE sku = 'milk_vinamilk_1l' AND branch = 'binh_thanh';")
    qty = cur.fetchone()[0]
    assert qty == 4  # Dưới mức min 20

    conn.close()


def test_seed_crm_and_approvals_integrity():
    """Kiểm tra CRM (khách hàng, đơn hàng) và hàng đợi duyệt approvals."""
    main()

    # CRM
    conn_crm = sqlite3.connect(VAR_DIR / "crm.db")
    cur_crm = conn_crm.cursor()
    cur_crm.execute("SELECT COUNT(*) FROM customers;")
    assert cur_crm.fetchone()[0] >= 3
    cur_crm.execute("SELECT COUNT(*) FROM orders;")
    assert cur_crm.fetchone()[0] > 0
    conn_crm.close()

    # Approvals
    conn_apr = sqlite3.connect(VAR_DIR / "approvals.db")
    cur_apr = conn_apr.cursor()
    cur_apr.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending_approval';")
    assert cur_apr.fetchone()[0] >= 1
    conn_apr.close()


def test_seed_deterministic_hashes():
    """Tiêu chí nghiệm thu cốt lõi: Chạy seed 2 lần liên tiếp cho cùng kết quả mã băm SHA-256."""
    main()
    h1 = compute_db_hashes()

    main()
    h2 = compute_db_hashes()

    assert h1 == h2, "Mã hash giữa 2 lần chạy seed không khớp nhau!"
    assert len(h1) == 5, f"Cần tính đủ hash của 5 database, nhưng chỉ có {len(h1)}"
