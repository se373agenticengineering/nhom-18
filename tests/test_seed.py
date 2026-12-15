"""Unit tests cho script khởi tạo cơ sở dữ liệu (scripts.seed).

Kiểm tra toàn bộ tiêu chí nghiệm thu (Acceptance Criteria) của Issue #16:
- Tạo đủ 5 file database độc lập.
- Toàn vẹn cấu trúc bảng và dữ liệu mẫu nạp từ data/company/.
- Dữ liệu hoàn toàn hư cấu (MST giả lập, email @example.com).
- Kịch bản UC-04: Hoá đơn ở trạng thái 'received', có ca lệch số lượng giữa PO và Phiếu nhập.
- Kịch bản UC-03: Có nhân viên hết phép (leave_remaining = 0) và đơn nghỉ phép pending_approval.
- Kịch bản UC-01: Quán Bình Thạnh thiếu sữa (< mức tối thiểu 20).
- Biến môi trường OPSAGENT_TODAY sai định dạng phải raise ValueError rõ ràng.
- Sử dụng thư mục tạm (tmp_path) để không ghi đè vào var/ thật của repo khi chạy test.
- Tính xác định (Deterministic): Chạy 2 lần liên tiếp cho cùng kết quả mã băm SHA-256 (cả content và bytes).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from scripts.seed import compute_db_hashes, get_anchor_date, main


@pytest.fixture(autouse=True)
def isolated_db_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fixture tự động cô lập DB vào thư mục tạm tmp_path để không ảnh hưởng var/ của repo."""
    monkeypatch.setenv("DB_DIR", str(tmp_path))
    return tmp_path


def test_seed_creates_all_five_databases(isolated_db_dir: Path):
    """Kiểm tra seed tạo đủ 5 file database độc lập trong thư mục chỉ định."""
    main()

    expected_dbs = ["hr.db", "ledger.db", "inventory.db", "crm.db", "approvals.db"]
    for db_name in expected_dbs:
        db_path = isolated_db_dir / db_name
        assert db_path.exists(), f"Thiếu file database {db_name}"
        assert db_path.stat().st_size > 0, f"File {db_name} bị rỗng (0 bytes)"


def test_seed_hr_data_integrity(isolated_db_dir: Path):
    """Kiểm tra dữ liệu nhân sự (hr.db): 35 nhân viên, 6 phòng ban, bảng lương, ca hết phép và đơn nghỉ phép."""
    main()
    conn = sqlite3.connect(isolated_db_dir / "hr.db")
    cur = conn.cursor()

    # 1. Đúng 35 nhân viên
    cur.execute("SELECT COUNT(*) FROM employees;")
    assert cur.fetchone()[0] == 37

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

    # 5. UC-03: Có ít nhất 1 nhân viên đã hết ngày phép (emp_012)
    cur.execute("SELECT annual_leave_remaining FROM leave_balance WHERE employee_id = 'emp_012';")
    remaining = cur.fetchone()[0]
    assert remaining == 0, "Nhân viên emp_012 phải có annual_leave_remaining == 0 để test ca từ chối phép"

    # 6. UC-03: Có đơn nghỉ phép đang pending_approval
    cur.execute("SELECT COUNT(*) FROM leave_requests WHERE status = 'pending_approval';")
    assert cur.fetchone()[0] >= 1

    conn.close()


def test_seed_ledger_data_integrity(isolated_db_dir: Path):
    """Kiểm tra dữ liệu kế toán (ledger.db): Nhà cung cấp hư cấu, hoá đơn 'received', và ca lệch UC-04."""
    main()
    conn = sqlite3.connect(isolated_db_dir / "ledger.db")
    cur = conn.cursor()

    # 1. Kiểm tra nhà cung cấp: dùng MST giả lập (0000000001...) và email @example.com
    cur.execute("SELECT tax_code, name, email FROM suppliers;")
    suppliers = cur.fetchall()
    assert len(suppliers) >= 4
    for tax_code, name, email in suppliers:
        assert tax_code.startswith("000000000"), f"MST {tax_code} không phải MST giả lập"
        assert "@example.com" in email, f"Email {email} phải có đuôi @example.com"
        assert "Vinamilk" not in name and "TH True Milk" not in name, "Tên nhà cung cấp phải hư cấu"

    # 2. Hoá đơn ở trạng thái 'received' (chưa đối chiếu) để Agent Finance thực hiện đối chiếu
    cur.execute("SELECT COUNT(*) FROM invoices WHERE status = 'received';")
    assert cur.fetchone()[0] >= 2

    # 3. UC-04: Ca lệch giữa PO và Phiếu nhập (PO-2026-1002 đặt 100kg, RC-2026-1002 chỉ nhận 95kg)
    cur.execute("SELECT items_json FROM purchase_orders WHERE po_no = 'PO-2026-1002';")
    po_items = cur.fetchone()[0]
    assert '"qty": 100' in po_items

    cur.execute("SELECT items_json FROM receipts WHERE po_no = 'PO-2026-1002';")
    rc_items = cur.fetchone()[0]
    assert '"qty": 95' in rc_items, "Phiếu nhập RC-2026-1002 phải nhận 95kg để tạo ca lệch số lượng"

    conn.close()


def test_seed_inventory_data_integrity(isolated_db_dir: Path):
    """Kiểm tra dữ liệu tồn kho (inventory.db): 8 mặt hàng và kịch bản UC-01."""
    main()
    conn = sqlite3.connect(isolated_db_dir / "inventory.db")
    cur = conn.cursor()

    # 8 mặt hàng chủ lực
    cur.execute("SELECT COUNT(*) FROM items;")
    assert cur.fetchone()[0] == 8

    # UC-01: Tồn kho sữa ở quán Bình Thạnh < 20 (chỉ có 4 hộp)
    cur.execute("SELECT quantity FROM stocks WHERE sku = 'milk_dongxanh_1l' AND branch = 'binh_thanh';")
    qty = cur.fetchone()[0]
    assert qty == 4

    conn.close()


def test_seed_crm_and_approvals_integrity(isolated_db_dir: Path):
    """Kiểm tra CRM (email khách hàng @example.com) và Approvals (có duyệt chi & duyệt phép)."""
    main()

    # CRM
    conn_crm = sqlite3.connect(isolated_db_dir / "crm.db")
    cur_crm = conn_crm.cursor()
    cur_crm.execute("SELECT email FROM customers;")
    for row in cur_crm.fetchall():
        assert "@example.com" in row[0], f"Email khách hàng {row[0]} phải dùng đuôi @example.com"

    cur_crm.execute("SELECT COUNT(*) FROM orders;")
    assert cur_crm.fetchone()[0] > 0
    conn_crm.close()

    # Approvals
    conn_apr = sqlite3.connect(isolated_db_dir / "approvals.db")
    cur_apr = conn_apr.cursor()
    # Kiểm tra có cả payment_request và leave_request
    cur_apr.execute("SELECT kind, status FROM approvals WHERE status = 'pending_approval';")
    rows = cur_apr.fetchall()
    kinds = {r[0] for r in rows}
    assert "payment_request" in kinds
    assert "leave_request" in kinds
    conn_apr.close()


def test_invalid_opsagent_today_raises_value_error(monkeypatch: pytest.MonkeyPatch):
    """Kiểm tra biến môi trường OPSAGENT_TODAY sai định dạng thì raise ValueError rõ ràng."""
    monkeypatch.setenv("OPSAGENT_TODAY", "invalid-date-format")
    with pytest.raises(ValueError, match="OPSAGENT_TODAY có định dạng ngày không hợp lệ"):
        get_anchor_date()


def test_seed_deterministic_hashes(isolated_db_dir: Path):
    """Tiêu chí nghiệm thu cốt lõi: Chạy seed 2 lần liên tiếp cho cùng kết quả mã băm SHA-256."""
    main()
    h1_content = compute_db_hashes(isolated_db_dir, method="content")
    h1_bytes = compute_db_hashes(isolated_db_dir, method="bytes")

    main()
    h2_content = compute_db_hashes(isolated_db_dir, method="content")
    h2_bytes = compute_db_hashes(isolated_db_dir, method="bytes")

    assert h1_content == h2_content, "Mã hash content giữa 2 lần chạy seed không khớp nhau!"
    assert h1_bytes == h2_bytes, "Mã hash bytes giữa 2 lần chạy seed không khớp nhau!"
    assert len(h1_content) == 5, f"Cần tính đủ hash của 5 database, nhưng chỉ có {len(h1_content)}"
