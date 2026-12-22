"""Sinh bộ dữ liệu trình diễn theo ngày hiện tại từ fixture `data/company` (toàn bộ hư cấu, tất định theo ngày).

Fixture gốc neo ở 2026-10-28 và dùng cho test, eval. Bộ này thêm khoảng 8 tuần đơn hàng, khách, deal, ca làm,
chấm công và công nợ gần ngày hôm nay để demo có số liệu. Chạy: `python scripts/seed.py --demo`.
"""

from __future__ import annotations

import copy
import json
import random
from datetime import date, datetime, timedelta

DEALS_SCHEMA = """CREATE TABLE IF NOT EXISTS sales_deals (
    customer_id TEXT PRIMARY KEY, stage TEXT NOT NULL, note TEXT NOT NULL,
    value INTEGER NOT NULL DEFAULT 0, owner TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT '')"""
SHOPS = ("q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc")
# Tồn kho riêng từng quán để số liệu không giống hệt nhau; Q1 và kho giữ theo fixture.
SHOP_STOCK = {
    "q3": {
        "coffee_beans_arabica": 2,
        "coffee_beans_robusta": 19,
        "milk_dongxanh_1l": 34,
        "milk_thanhbinh_1l": 28,
        "paper_cup_large": 240,
        "paper_cup_medium": 60,
        "syrup_caramel": 12,
        "syrup_vanilla": 7,
    },
    "binh_thanh": {
        "coffee_beans_arabica": 18,
        "coffee_beans_robusta": 22,
        "milk_dongxanh_1l": 4,
        "milk_thanhbinh_1l": 0,
        "paper_cup_large": 320,
        "paper_cup_medium": 260,
        "syrup_caramel": 9,
        "syrup_vanilla": 4,
    },
    "phu_nhuan": {
        "coffee_beans_arabica": 16,
        "coffee_beans_robusta": 12,
        "milk_dongxanh_1l": 26,
        "milk_thanhbinh_1l": 41,
        "paper_cup_large": 90,
        "paper_cup_medium": 310,
        "syrup_caramel": 6,
        "syrup_vanilla": 14,
    },
    "thu_duc": {
        "coffee_beans_arabica": 31,
        "coffee_beans_robusta": 40,
        "milk_dongxanh_1l": 18,
        "milk_thanhbinh_1l": 22,
        "paper_cup_large": 150,
        "paper_cup_medium": 280,
        "syrup_caramel": 0,
        "syrup_vanilla": 8,
    },
}
ORDER_DAYS = 56
SHIFT_PAST_DAYS = 28
SHIFT_FUTURE_DAYS = 28
MENU = (("Cà phê đen", 29000), ("Cà phê sữa", 35000), ("Bạc xỉu", 39000), ("Cà phê muối", 39000))
SHOP_WEIGHT = {"q1": 1.35, "q3": 1.1, "binh_thanh": 0.95, "phu_nhuan": 0.85, "thu_duc": 0.75}

# (mã, tên, hạng, điểm): tên hư cấu; email dùng miền .example, số điện thoại dạng 0900 000 xxx.
CUSTOMERS = (
    ("cust_001", "Trần Nam", "gold", 350),
    ("cust_002", "Lê Thảo", "silver", 120),
    ("cust_003", "Nguyễn Khang", "standard", 40),
    ("cust_004", "Quán Mây Chiều - chị Hạnh (Đà Lạt)", "silver", 180),
    ("cust_005", "Tiệm bánh Nắng Sớm", "gold", 420),
    ("cust_006", "Văn phòng Khởi Nghiệp Xanh", "gold", 510),
    ("cust_007", "Nhà sách Trang Giấy", "silver", 160),
    ("cust_008", "Công ty Ánh Dương", "platinum", 980),
    ("cust_009", "Khách sạn Hoa Sứ", "platinum", 1240),
    ("cust_010", "Quán Góc Phố - anh Tuấn", "silver", 210),
    ("cust_011", "Homestay Đồi Thông", "standard", 60),
    ("cust_012", "Studio Ảnh Mùa Thu", "standard", 35),
    ("cust_013", "Trung tâm Anh ngữ Sao Mai", "gold", 390),
    ("cust_014", "Nhà hàng Bếp Quê", "gold", 460),
    ("cust_015", "Quán Lá Me - chị Vy", "standard", 80),
    ("cust_016", "Coworking Tầng Mây", "platinum", 870),
    ("cust_017", "Phòng gym Nhịp Đập", "standard", 25),
    ("cust_018", "Tiệm hoa Cỏ Dại", "standard", 45),
    ("cust_019", "Công ty Phần mềm Lá Phong", "gold", 530),
    ("cust_020", "Spa An Nhiên", "silver", 140),
    ("cust_021", "Quán Bên Sông - anh Phúc", "silver", 190),
    ("cust_022", "Trường mầm non Vườn Xanh", "standard", 70),
    ("cust_023", "Phạm Minh", "standard", 15),
    ("cust_024", "Hoàng Tuấn", "standard", 55),
    ("cust_025", "Mai Phương", "silver", 115),
    ("cust_026", "Đặng Thu Hà", "standard", 30),
    ("cust_027", "Bùi Quốc Bảo", "silver", 130),
    ("cust_028", "Võ Ngọc Lan", "standard", 20),
)
# (mã khách, giai đoạn, giá trị dự kiến mỗi tháng, ghi chú, số ngày từ lần cập nhật cuối)
DEALS = (
    ("cust_004", "qualified", 5_600_000, "Muốn lấy cà phê rang xay hằng tháng, chờ báo giá.", 1),
    ("cust_005", "won", 7_200_000, "Đã ký cung cấp cà phê hạt cho hai cửa hàng.", 12),
    ("cust_006", "proposal", 4_800_000, "Đã gửi báo giá cà phê cho văn phòng 60 người.", 3),
    ("cust_008", "won", 12_500_000, "Hợp đồng cà phê và trà cho hai toà nhà.", 20),
    ("cust_009", "proposal", 18_000_000, "Đang so giá cà phê phòng nghỉ với nhà cung cấp cũ.", 4),
    ("cust_010", "lead", 3_000_000, "Gặp tại hội chợ, muốn thử mẫu rang đậm.", 2),
    ("cust_011", "lead", 1_500_000, "Hỏi giá gói nhỏ cho khách lưu trú.", 6),
    ("cust_013", "qualified", 3_600_000, "Cần máy pha và cà phê cho phòng giáo viên.", 5),
    ("cust_014", "won", 6_400_000, "Đặt trà lài và trà ô long định kỳ.", 15),
    ("cust_015", "lost", 2_400_000, "Đã chọn nhà cung cấp gần quán hơn.", 18),
    ("cust_016", "proposal", 9_900_000, "Xin chiết khấu thêm nếu ký một năm.", 2),
    ("cust_019", "qualified", 5_200_000, "Muốn dùng thử một tháng trước khi ký.", 7),
    ("cust_020", "lead", 1_200_000, "Quan tâm trà sen phục vụ khách chờ.", 9),
    ("cust_021", "won", 4_100_000, "Lấy hàng hai tuần một lần.", 25),
    ("cust_022", "lost", 900_000, "Ngân sách năm nay đã hết.", 30),
)
DEAL_OWNERS = ("emp_013", "emp_018", "emp_023", "emp_028", "emp_033")


def _shift_day(value: str, delta: timedelta) -> str:
    return (date.fromisoformat(value[:10]) + delta).isoformat() + value[10:]


def _customers(today: date) -> list[dict]:
    rows = []
    for number, (cid, name, tier, points) in enumerate(CUSTOMERS, start=1):
        rows.append(
            {
                "customer_id": cid,
                "name": name,
                "phone": f"0900000{number:03d}",
                "email": f"khach{number:02d}@khachhang.example",
                "tier": tier,
                "points": points,
                "created_at": (today - timedelta(days=30 + number * 17)).isoformat(),
            }
        )
    # Hộp thư CSKH mẫu dùng ba địa chỉ này để nhận ra khách
    for row, email in zip(rows, ("nam.tran", "thao.le", "khang.nguyen"), strict=False):
        row["email"] = f"{email}@example.com"
    return rows


def _orders(today: date, rng: random.Random) -> list[dict]:
    rows = []
    regulars = [c[0] for c in CUSTOMERS]
    for back in range(ORDER_DAYS, -1, -1):
        day = today - timedelta(days=back)
        growth = 1 + 0.12 * (ORDER_DAYS - back) / ORDER_DAYS
        weekend = 1.3 if day.weekday() >= 5 else 1.0
        for shop in SHOPS:
            count = round(16 * SHOP_WEIGHT[shop] * weekend * growth * rng.uniform(0.85, 1.15))
            for _ in range(count if back else max(1, count // 3)):  # hôm nay mới bán được một phần ngày
                lines = [
                    {"item": name, "qty": rng.choice((1, 1, 2, 2, 3, 4)), "price": price}
                    for name, price in rng.sample(MENU, rng.choice((1, 1, 2, 3)))
                ]
                rows.append(
                    {
                        "order_id": f"ord_{len(rows) + 1:05d}",
                        "branch": shop,
                        "customer_id": rng.choice(regulars) if rng.random() < 0.3 else None,
                        "order_date": day.isoformat(),
                        "total_amount": sum(x["qty"] * x["price"] for x in lines),
                        "payment_method": rng.choice(("cash", "qr", "qr", "card")),
                        "items_json": json.dumps(lines, ensure_ascii=False),
                    }
                )
    return rows


def _roster(data: dict, today: date, rng: random.Random) -> tuple[list[dict], list[dict], list[dict]]:
    """Ca làm, chấm công và đáp án các bất thường cài sẵn (để đo tỉ lệ phát hiện)."""
    shifts, attendance, planted = [], [], []
    kinds = (("morning", "06:30", "14:30"), ("evening", "14:30", "22:30"))
    for shop in (*SHOPS, "kho_go_vap"):
        crew = [e for e in data["employees"] if e["branch"] == shop and e["status"] == "active"]
        for index, employee in enumerate(crew):
            for offset in range(-SHIFT_PAST_DAYS, SHIFT_FUTURE_DAYS + 1):
                day = today + timedelta(days=offset)
                if day.weekday() == index % 7:  # mỗi người nghỉ một ngày cố định trong tuần
                    continue
                kind, start, end = kinds[(index + day.isocalendar().week) % 2]
                shifts.append(
                    {
                        "shift_id": f"sh_{len(shifts) + 1:05d}",
                        "employee_id": employee["employee_id"],
                        "branch": shop,
                        "shift_date": day.isoformat(),
                        "shift_type": kind,
                        "start_time": start,
                        "end_time": end,
                    }
                )
                if offset >= 0:
                    continue
                begin = datetime.combine(day, datetime.strptime(start, "%H:%M").time())
                finish = datetime.combine(day, datetime.strptime(end, "%H:%M").time())
                came = begin + timedelta(minutes=rng.randint(-12, 9))  # trễ tới 10 phút vẫn trong mức cho phép
                left: datetime | None = finish + timedelta(minutes=rng.randint(0, 45))
                roll, issue = rng.random(), None
                if roll < 0.04:
                    issue, came = "late", begin + timedelta(minutes=rng.randint(12, 55))
                elif roll < 0.06:
                    issue, left = "missing_check_out", None
                elif roll < 0.075:
                    issue, left = "excess_overtime", finish + timedelta(minutes=rng.randint(125, 200))
                number = f"att_{len(attendance) + 1:05d}"
                attendance.append(
                    {
                        "attendance_id": number,
                        "employee_id": employee["employee_id"],
                        "branch": shop,
                        "work_date": day.isoformat(),
                        "check_in": came.strftime("%H:%M:%S"),
                        "check_out": left.strftime("%H:%M:%S") if left else None,
                        "status": "late" if issue == "late" else "on_time",
                    }
                )
                if issue:
                    planted.append({"attendance_id": number, "type": issue})
    return shifts, attendance, planted


def _purchases(data: dict, today: date) -> None:
    """Bốn đơn mua đã nhận đủ và hoá đơn đến hạn trong 7 ngày tới (hạn thanh toán 15 ngày)."""
    plans = (
        ("0000000001", "milk_dongxanh_1l", 120, 32000, 14),
        ("0000000002", "coffee_beans_robusta", 60, 150000, 12),
        ("0000000003", "milk_thanhbinh_1l", 90, 31000, 10),
        ("0000000004", "paper_cup_medium", 2000, 900, 9),
    )
    items = {i["sku"]: i["name"] for i in data["items"]}
    for number, (tax, sku, qty, price, back) in enumerate(plans, start=1):
        if sku not in items:
            sku = next(iter(items))
        day = today - timedelta(days=back)
        total = qty * price
        line = {"sku": sku, "name": items[sku], "qty": qty, "price": price, "amount": total}
        data["purchase_orders"].append(
            {
                "po_no": f"PO-{day:%Y}-20{number:02d}",
                "supplier_tax_code": tax,
                "order_date": (day - timedelta(days=2)).isoformat(),
                "total_amount": total,
                "status": "received",
                "items_json": json.dumps([line], ensure_ascii=False),
                "branch": "kho_go_vap",
            }
        )
        data["receipts"].append(
            {
                "receipt_no": f"RC-{day:%Y}-20{number:02d}",
                "po_no": f"PO-{day:%Y}-20{number:02d}",
                "receipt_date": day.isoformat(),
                "received_by": "emp_010",
                "status": "completed",
                "items_json": json.dumps([{"sku": sku, "qty": qty, "status": "ok"}], ensure_ascii=False),
                "branch": "kho_go_vap",
            }
        )
        data["invoices"].append(
            {
                "invoice_no": f"INV-{day:%y%m}-{number:03d}",
                "supplier_tax_code": tax,
                "po_no": f"PO-{day:%Y}-20{number:02d}",
                "invoice_date": day.isoformat(),
                "total_amount": total,
                "vat_amount": round(total * 0.08),
                "status": "received",
                "file_path": None,
            }
        )


def _leave(data: dict, today: date) -> None:
    """Đơn nghỉ đã duyệt trong 7 ngày tới để báo cáo tuần có mục nhân sự."""
    for number, (employee_id, start, length, reason) in enumerate(
        (("emp_019", 2, 1, "Nghỉ việc gia đình"), ("emp_024", 3, 2, "Nghỉ phép năm")), start=1
    ):
        first = today + timedelta(days=start)
        data["leave_requests"].append(
            {
                "request_id": f"lr_demo_{number}",
                "employee_id": employee_id,
                "date_from": first.isoformat(),
                "date_to": (first + timedelta(days=length - 1)).isoformat(),
                "reason": reason,
                "status": "approved",
                "approval_id": None,
                "created_at": (today - timedelta(days=3)).isoformat(),
            }
        )


def _transfers(data: dict, today: date) -> None:
    """Mỗi quán có chuyến chuyển hàng, đủ các chặng từ chờ duyệt tới đã nhận, kèm phiếu duyệt."""

    def at(back: int, clock: str) -> str:
        return f"{(today - timedelta(days=back)).isoformat()}T{clock}:00+07:00"

    trips = [
        ("demo_1", "milk_dongxanh_1l", "q1", 40, "emp_011", 4, "received", 36, "Bốn hộp bị móp khi vận chuyển."),
        ("demo_2", "coffee_beans_robusta", "q1", 10, "emp_011", 1, "delivered", None, None),
        ("demo_3", "paper_cup_medium", "q3", 200, "emp_016", 1, "in_transit", None, None),
        ("demo_4", "coffee_beans_arabica", "binh_thanh", 15, "emp_021", 3, "received", 15, None),
        ("demo_5", "coffee_beans_robusta", "phu_nhuan", 10, "emp_026", 1, "ready", None, None),
        ("demo_6", "paper_cup_large", "thu_duc", 100, "emp_031", 1, "pending_approval", None, None),
    ]
    names = {row["sku"]: row for row in data["items"]}
    for key, sku, branch, quantity, owner, back, status, received, reason in trips:
        done, waiting = status == "received", status == "pending_approval"
        moved = status in {"in_transit", "delivered", "received"}
        row = {
            "request_id": f"stk_{key}",
            "sku": sku,
            "branch": branch,
            "quantity": quantity,
            "status": status,
            "approval_id": f"apr_stk_{key}",
            "created_by": owner,
            "created_at": at(back, "08:30"),
            "approval_status": "pending_approval" if waiting else "approved",
            "warehouse_user_id": "emp_010" if moved else None,
            "driver_user_id": "emp_driver_001" if moved else None,
            "assignment_id": f"asg_{key}" if moved else None,
            "handed_over_at": at(back, "09:40") if moved else None,
            "picked_up_at": at(back, "10:05") if moved else None,
            "delivered_at": at(back, "11:20") if status in {"delivered", "received"} else None,
            "received_at": at(back, "11:45") if done else None,
            "received_by": owner if done else None,
            "received_quantity": received,
            "discrepancy_reason": reason,
        }
        data["stock_requests"].append(row)
        payload = {k: row[k] for k in ("request_id", "sku", "branch", "quantity")} | {"emergency": 0}
        item = names[sku]
        data["approvals"].append(
            {
                "approval_id": row["approval_id"],
                "run_id": f"run_{key}",
                "kind": "stock_request",
                "title": f"Yêu cầu chuyển hàng {item['name']} ({quantity} {item['unit']})",
                "payload_json": json.dumps(payload, ensure_ascii=False),
                "requested_by": owner,
                "approver_user_id": "emp_009",
                "status": "pending_approval" if waiting else "approved",
                "created_at": at(back, "08:30"),
                "decided_at": None if waiting else at(back, "09:10"),
                "decision_note": None,
            }
        )


def build(source: dict, today: date) -> tuple[dict, dict]:
    """`(dữ liệu theo bảng, phần thêm)`; phần thêm gồm deal và đáp án chấm công. Cùng ngày cho cùng kết quả."""
    data = copy.deepcopy(source)
    rng = random.Random(f"gomoc-{today.isoformat()}")
    delta = today - date.fromisoformat(data["company"][0]["as_of"])
    data["company"][0]["as_of"] = today.isoformat()

    data["customers"] = _customers(today)
    data["orders"] = _orders(today, rng)
    data["shifts"], data["attendance"], planted = _roster(data, today, rng)

    for row in data["leave_requests"]:
        for key in ("date_from", "date_to", "created_at"):
            row[key] = _shift_day(row[key], delta)
    for row in data["approvals"]:
        row["created_at"] = _shift_day(row["created_at"], delta)
        payload = json.loads(row["payload_json"])
        for key in ("date_from", "date_to"):
            if key in payload:
                payload[key] = _shift_day(payload[key], delta)
        row["payload_json"] = json.dumps(payload, ensure_ascii=False)
    for row in data["stocks"]:
        row["updated_at"] = _shift_day(row["updated_at"], delta)
        row["quantity"] = SHOP_STOCK.get(row["branch"], {}).get(row["sku"], row["quantity"])
    for row in data["leave_balance"]:
        row["year"] = today.year

    months = [(today.replace(day=1) - timedelta(days=1)).replace(day=1)]
    months.append((months[0] - timedelta(days=1)).replace(day=1))
    known = sorted({row["month"] for row in data["payroll"]}, reverse=True)
    rename = {old: f"{new:%Y-%m}" for old, new in zip(known, months, strict=False)}
    data["payroll"] = [row | {"month": rename[row["month"]]} for row in data["payroll"] if row["month"] in rename]

    _transfers(data, today)
    _purchases(data, today)
    _leave(data, today)
    deals = [
        {
            "customer_id": cid,
            "stage": stage,
            "note": note,
            "value": value,
            "owner": DEAL_OWNERS[i % len(DEAL_OWNERS)],
            "updated_at": (today - timedelta(days=back)).isoformat(),
        }
        for i, (cid, stage, value, note, back) in enumerate(DEALS)
    ]
    return data, {"deals": deals, "planted_attendance": planted}


def insert_deals(conn, deals: list[dict]) -> None:
    """Ghi deal mẫu vào `crm.db`; cùng cấu trúc bảng với `opsagent.sales.crm.DEALS_SCHEMA`."""
    conn.execute(DEALS_SCHEMA)
    conn.executemany(
        "INSERT INTO sales_deals (customer_id,stage,note,value,owner,updated_at) "
        "VALUES (:customer_id,:stage,:note,:value,:owner,:updated_at)",
        deals,
    )
    conn.commit()
