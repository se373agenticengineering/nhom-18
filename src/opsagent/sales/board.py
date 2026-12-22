"""Dữ liệu chỉ đọc cho trang CRM: danh sách khách, hồ sơ một khách, bảng deal và báo giá đã lập.

Route kiểm quyền trước khi gọi. Các hàm này không thuộc MCP hay allowlist của agent.
"""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from opsagent.cs.policy_catalog import load_inbox_items
from opsagent.sales.crm import SalesError, ensure_deals, normalize_name, phone_key

STAGES = ("lead", "qualified", "proposal", "won", "lost")
TIERS = ("standard", "silver", "gold", "platinum")
_CUSTOMER = "customer_id,name,phone,email,tier,points,created_at"


def _open(db_dir, name="crm.db"):
    path = Path(db_dir) / name
    if not path.is_file():
        raise SalesError("tool_error", "Chưa có dữ liệu CRM. Hãy nạp dữ liệu trước.")
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _names(db_dir):
    """Tên nhân viên để hiện người phụ trách thay cho mã."""
    if not (Path(db_dir) / "hr.db").is_file():
        return {}
    with closing(_open(db_dir, "hr.db")) as conn:
        return dict(conn.execute("SELECT employee_id,name FROM employees").fetchall())


def _deals(conn):
    with conn:
        ensure_deals(conn)
    return {row["customer_id"]: dict(row) for row in conn.execute("SELECT * FROM sales_deals")}


def list_customers(db_dir, *, query="", tier="", stage="", page=1, size=10):
    """Lọc theo tên không dấu, số điện thoại, email hoặc mã; `stage='none'` là khách chưa có deal."""
    if (tier and tier not in TIERS) or (stage and stage not in (*STAGES, "none")):
        raise SalesError("validation_failed", "Bộ lọc khách hàng không hợp lệ.")
    with closing(_open(db_dir)) as conn:
        rows = [dict(r) for r in conn.execute(f"SELECT {_CUSTOMER} FROM customers")]
        deals = _deals(conn)
        spent = {
            r["customer_id"]: dict(r)
            for r in conn.execute(
                "SELECT customer_id,COUNT(*) AS order_count,SUM(total_amount) AS revenue,MAX(order_date) AS last_order "
                "FROM orders WHERE customer_id IS NOT NULL GROUP BY customer_id"
            )
        }
    text, number = normalize_name(query), phone_key(query)
    found = []
    for row in rows:
        deal = deals.get(row["customer_id"])
        if tier and row["tier"] != tier:
            continue
        if stage and (deal["stage"] if deal else "none") != stage:
            continue
        haystack = normalize_name(f"{row['name']} {row['email'] or ''} {row['customer_id']}")
        if text and text not in haystack and not (len(number) >= 3 and number in phone_key(row["phone"])):
            continue
        orders = spent.get(row["customer_id"], {})
        found.append(
            row
            | {
                "stage": deal["stage"] if deal else None,
                "deal_value": deal["value"] if deal else 0,
                "order_count": orders.get("order_count", 0),
                "revenue": orders.get("revenue", 0),
                "last_order": orders.get("last_order"),
            }
        )
    found.sort(key=lambda r: (-r["revenue"], normalize_name(r["name"])))
    pages = max(1, -(-len(found) // size))
    page = min(max(page, 1), pages)
    return {"customers": found[(page - 1) * size : page * size], "total": len(found), "page": page, "pages": pages}


def deal_board(db_dir):
    """Deal theo năm giai đoạn, kèm số lượng và tổng giá trị từng cột."""
    names = _names(db_dir)
    with closing(_open(db_dir)) as conn:
        deals = _deals(conn)
        people = {r["customer_id"]: dict(r) for r in conn.execute("SELECT customer_id,name,tier FROM customers")}
    columns = []
    for stage in STAGES:
        items = [
            d
            | {
                "customer_name": people[d["customer_id"]]["name"],
                "tier": people[d["customer_id"]]["tier"],
                "owner_name": names.get(d["owner"], ""),
            }
            for d in deals.values()
            if d["stage"] == stage and d["customer_id"] in people
        ]
        items.sort(key=lambda d: (-d["value"], d["customer_id"]))
        columns.append({"stage": stage, "count": len(items), "total": sum(d["value"] for d in items), "deals": items})
    return {"columns": columns}


def record_quote(db_dir, quote, identity, save_file):
    """Lưu số liệu báo giá cạnh file DOCX để trang danh sách không phải đọc lại DOCX."""
    path = Path(db_dir) / "quotes" / f"{quote['quote_id']}.json"
    if path.is_file():
        return
    keys = ("quote_id", "customer_id", "customer_name", "lines", "subtotal", "discount", "discount_amount", "total")
    data = {k: quote[k] for k in keys} | {
        "requested_by": identity.user_id,
        "created_at": datetime.now(UTC).isoformat(),
    }
    save_file(db_dir, path.name, json.dumps(data, ensure_ascii=False).encode())


def list_quotes(db_dir, identity, customer_id=None):
    """Báo giá của chính người xem; trưởng phòng thấy thêm phiếu mình duyệt, giám đốc thấy tất cả."""
    folder, names, found = Path(db_dir) / "quotes", _names(db_dir), {}
    if (Path(db_dir) / "approvals.db").is_file():
        with closing(_open(db_dir, "approvals.db")) as conn:
            for row in conn.execute("SELECT * FROM approvals WHERE kind='sales_quote'"):
                quote = json.loads(row["payload_json"])
                found[quote["quote_id"]] = quote | {
                    "requested_by": row["requested_by"],
                    "approver_user_id": row["approver_user_id"],
                    "created_at": row["created_at"],
                    "decision_note": row["decision_note"],
                    "status": {"pending_approval": "waiting_approval"}.get(row["status"], row["status"]),
                }
    for path in folder.glob("quote_*.json"):
        quote = json.loads(path.read_text(encoding="utf-8"))
        if (folder / f"{quote['quote_id']}.docx").is_file():
            found[quote["quote_id"]] = found.get(quote["quote_id"], {}) | quote | {"status": "saved"}
    shown = []
    for quote in found.values():
        mine = quote["requested_by"] == identity.user_id
        director = identity.role == "director"
        if not (mine or director or quote.get("approver_user_id") == identity.user_id):
            continue
        if customer_id and quote["customer_id"] != customer_id:
            continue
        saved = quote["status"] == "saved"
        shown.append(
            quote
            | {
                "requested_by_name": names.get(quote["requested_by"], ""),
                "mine": mine,
                "can_download": saved and (mine or director),
                "has_draft": saved and (folder / f"{quote['quote_id']}.eml").is_file(),
            }
        )
    shown.sort(key=lambda q: q["created_at"], reverse=True)
    return {"quotes": shown, "count": len(shown)}


def profile(db_dir, identity, customer_id, *, can_read_inbox=False):
    """Hồ sơ một khách. Thư CSKH chỉ hiện với người có quyền đọc hộp thư."""
    names = _names(db_dir)
    with closing(_open(db_dir)) as conn:
        row = conn.execute(f"SELECT {_CUSTOMER} FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
        if row is None:
            raise SalesError("not_found", "Không tìm thấy khách hàng.")
        deal = _deals(conn).get(customer_id)
        orders = [
            dict(r)
            for r in conn.execute(
                "SELECT order_id,branch,order_date,total_amount,items_json FROM orders WHERE customer_id=? "
                "ORDER BY order_date DESC,order_id DESC",
                (customer_id,),
            )
        ]
    for order in orders:
        order["items"] = json.loads(order.pop("items_json"))
    if deal:
        deal["owner_name"] = names.get(deal["owner"], "")
    quotes = list_quotes(db_dir, identity, customer_id)["quotes"]
    emails = None
    if can_read_inbox:
        keys = {customer_id, (row["email"] or "").lower()} - {""}
        emails = [
            {k: mail[k] for k in ("email_id", "subject", "received_at")}
            for mail in load_inbox_items()
            if mail.get("customer_id") in keys or str(mail.get("sender_email", "")).lower() in keys
        ]
    recent = orders[:10]
    timeline = [{"at": o["order_date"], "kind": "order", "amount": o["total_amount"]} for o in recent]
    timeline += [{"at": q["created_at"], "kind": "quote", "amount": q["total"], "status": q["status"]} for q in quotes]
    timeline += [{"at": m["received_at"], "kind": "email", "text": m["subject"]} for m in emails or []]
    if deal and deal["updated_at"]:
        timeline.append({"at": deal["updated_at"], "kind": "deal", "stage": deal["stage"], "text": deal["note"]})
    timeline.append({"at": row["created_at"], "kind": "created"})
    timeline.sort(key=lambda e: str(e["at"])[:10], reverse=True)
    return {
        "customer": dict(row),
        "deal": deal,
        "orders": recent,
        "order_count": len(orders),
        "revenue": sum(o["total_amount"] for o in orders),
        "quotes": quotes,
        "emails": emails,
        "timeline": timeline,
    }
