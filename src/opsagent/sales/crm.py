"""Ghi CRM theo xác nhận và kiểm trùng dưới khóa SQLite."""

import re
import unicodedata
from contextlib import closing
from datetime import UTC, datetime
from difflib import SequenceMatcher
from uuid import uuid4

from pydantic import BaseModel, Field


class SalesError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CustomerForm(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=8, max_length=24)
    email: str = Field(default="", max_length=254)
    confirm: bool = False
    acknowledged: list[str] = Field(default_factory=list, max_length=500)


def normalize_name(name):
    plain = unicodedata.normalize("NFKD", name.casefold().replace("đ", "d"))
    return " ".join("".join(c for c in plain if not unicodedata.combining(c)).split())


def phone_key(phone):
    digits = re.sub(r"[^0-9]", "", phone)
    return "0" + digits[2:] if digits.startswith("84") and len(digits) in (11, 12) else digits


def candidates(conn, name, phone):
    needle = normalize_name(name)
    number = phone_key(phone)
    found = []
    for row in conn.execute("SELECT customer_id,name,phone FROM customers ORDER BY customer_id"):
        match_name = normalize_name(row["name"])
        if (number and phone_key(row["phone"]) == number) or (
            needle and SequenceMatcher(None, needle, match_name).ratio() >= 0.85
        ):
            found.append(dict(row))
    return found


def create_customer(connect, form):
    if not 9 <= len(phone_key(form.phone)) <= 11 or not normalize_name(form.name):
        raise SalesError("validation_failed", "Kiểm tra họ tên và số điện thoại.")
    if form.email and not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+", form.email):
        raise SalesError("validation_failed", "Địa chỉ email không hợp lệ.")
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        matches = candidates(conn, form.name, form.phone)
        if any(phone_key(row["phone"]) == phone_key(form.phone) for row in matches):
            return {"status": "needs_confirmation", "customers": matches, "phone_conflict": True}
        if matches and (not form.confirm or set(form.acknowledged) != {row["customer_id"] for row in matches}):
            return {"status": "needs_confirmation", "customers": matches, "phone_conflict": False}
        if not form.confirm:
            return {"status": "proposed"}
        customer_id = "cus_" + uuid4().hex
        conn.execute(
            "INSERT INTO customers (customer_id,name,phone,email,created_at) VALUES (?,?,?,?,?)",
            (customer_id, form.name.strip(), phone_key(form.phone), form.email or None, datetime.now(UTC).isoformat()),
        )
    return {"status": "created", "customer_id": customer_id}


def update_deal(connect, customer_id, stage, note):
    if stage not in {"lead", "qualified", "proposal", "won", "lost"} or not 1 <= len(note.strip()) <= 2000:
        raise SalesError("validation_failed", "Giai đoạn hoặc ghi chú không hợp lệ.")
    with closing(connect()) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS sales_deals (
            customer_id TEXT PRIMARY KEY, stage TEXT NOT NULL, note TEXT NOT NULL)""")
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)).fetchone():
            raise SalesError("not_found", "Không tìm thấy mã khách hàng.")
        conn.execute(
            "INSERT INTO sales_deals VALUES (?,?,?) ON CONFLICT(customer_id) DO UPDATE "
            "SET stage=excluded.stage,note=excluded.note",
            (customer_id, stage, note.strip()),
        )
    return {"status": "updated", "customer_id": customer_id, "stage": stage}


def customer(connect, customer_id):
    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT customer_id,name,email,tier FROM customers WHERE customer_id=?", (customer_id,)
        ).fetchone()
    if row is None:
        raise SalesError("not_found", "Không tìm thấy mã khách hàng.")
    return dict(row)
