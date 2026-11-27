"""Validator số liệu báo cáo, **không dùng LLM** (spec UC-06 §6 K7).

Phần này là lớp (a), chạy trong luồng: mọi con số trong đoạn nhận xét phải nằm trong `MetricSection` của chính báo cáo.
Số nào không có thì nhận xét bị coi là bịa số: workflow cho LLM sửa tối đa 2 lần rồi bỏ nhận xét, gửi bảng số thuần.

Lớp (b), `SourceValidator`, chạy lại `source_query` của từng nhóm trực tiếp trên SQLite (mở `mode=ro`, đường mã
riêng, không dùng `SqliteSources`) rồi dựng lại các con số từ dòng thô và so với `MetricSection.data` (issue #54).
Nhóm nào lệch hoặc không đối chiếu được thì workflow bỏ số của nhóm đó và ghi vào cảnh báo, không gửi số chưa kiểm.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

from opsagent.scheduler.schemas import MetricSection, WeeklyReport

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_THOUSANDS = re.compile(r"^\d{1,3}(?:[.,]\d{3})+$")
_PERIOD = re.compile(r"\b\d{4}-W\d{2}\b")


def normalize(token: str) -> str:
    """`1.234.000` và `1,234,000` → `1234000`; `12,5` → `12.5`; `007` → `7`."""
    if _THOUSANDS.match(token):
        token = re.sub(r"[.,]", "", token)
    else:
        token = token.replace(",", ".")
    try:
        value = float(token)
    except ValueError:
        return token
    return str(int(value)) if value == int(value) else str(value)


def numbers_in_text(text: str) -> set[str]:
    return {normalize(t) for t in _NUMBER.findall(_PERIOD.sub(" ", text))}


def _collect(value: Any, out: set[str]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.add(normalize(str(value)))
    elif isinstance(value, str):
        out |= numbers_in_text(value)  # ngày, mã SKU, số hoá đơn trong chuỗi cũng được trích dẫn
    elif isinstance(value, dict):
        for v in value.values():
            _collect(v, out)
    elif isinstance(value, list):
        out.add(str(len(value)))  # "3 chi nhánh" là đếm số dòng, không phải số bịa
        for v in value:
            _collect(v, out)


def allowed_numbers(report: WeeklyReport) -> set[str]:
    allowed: set[str] = {str(len(report.sections)), str(len(report.incomplete))}
    for section in report.sections:
        _collect(section.data, allowed)
    return allowed


def check_narrative(report: WeeklyReport) -> list[str]:
    """Danh sách số trong nhận xét không có trong dữ liệu; rỗng nghĩa là đạt (hoặc không có nhận xét)."""
    if not report.narrative:
        return []
    allowed = allowed_numbers(report)
    return sorted(n for n in numbers_in_text(report.narrative) if n not in allowed)


# ---- lớp (b): đối chiếu với nguồn --------------------------------------------------------------------------------

_DB_FILES = {"crm.db", "inventory.db", "hr.db", "ledger.db"}


def _fresh_rows(db_dir: Path, query_json: str) -> list[tuple]:
    """Chạy lại đúng truy vấn đã ghi trong section, chỉ đọc. Chỉ nhận SELECT trên bốn file nguồn."""
    query = json.loads(query_json)
    sql, name = str(query["sql"]), str(query["db"])
    if name not in _DB_FILES or not sql.lstrip().upper().startswith("SELECT"):
        raise ValueError("truy vấn nguồn không hợp lệ")
    uri = f"{(db_dir / name).resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
        return conn.execute(sql, query["params"]).fetchall()


def _figures(metric: str, rows: list[tuple]) -> dict[str, Any]:
    """Dựng lại các con số của nhóm từ dòng thô. Viết lại độc lập với `metrics.py`, không import từ đó."""
    if metric == "revenue_by_branch":
        branches = [{"branch": r[0], "orders": int(r[1]), "revenue": int(r[2])} for r in rows]
        return {
            "branches": branches,
            "total_orders": sum(b["orders"] for b in branches),
            "total_revenue": sum(b["revenue"] for b in branches),
        }
    if metric == "top_items":
        qty: Counter = Counter()
        money: Counter = Counter()
        for (items_json,) in rows:
            for line in json.loads(items_json):
                qty[line["item"]] += int(line["qty"])
                money[line["item"]] += int(line["qty"]) * int(line["price"])
        ranked = sorted(qty, key=lambda k: (-qty[k], -money[k], k))[:5]
        return {"items": [{"item": k, "qty": qty[k], "revenue": money[k]} for k in ranked]}
    if metric == "stock_below_min":
        return {
            "items": [
                {"sku": r[0], "name": r[1], "branch": r[2], "quantity": int(r[3]), "min": int(r[4])} for r in rows
            ]
        }
    if metric == "staff_on_leave":
        return {
            "leaves": [
                {"employee_id": r[1], "name": r[2], "branch": r[3], "date_from": r[4], "date_to": r[5]} for r in rows
            ]
        }
    if metric == "payables_due":
        invoices = [{"invoice_no": r[0], "supplier": r[1], "amount": int(r[2]), "due_date": r[3]} for r in rows]
        return {"invoices": invoices, "total_amount": sum(i["amount"] for i in invoices)}
    raise ValueError(f"nhóm số liệu lạ: {metric}")


class SourceValidator:
    """Đối chiếu từng con số trong báo cáo với truy vấn trực tiếp vào hệ thống nguồn (không dùng LLM).

    Gọi với `WeeklyReport`, trả `{nhóm: lý do}` cho nhóm lệch hoặc không đối chiếu được; rỗng nghĩa là mọi con số khớp.
    Không đối chiếu được (nguồn lỗi, truy vấn hỏng) cũng tính là lệch: không gửi con số chưa kiểm.
    """

    def __init__(self, db_dir: Path | str):
        self.db_dir = Path(db_dir)

    def check_section(self, section: MetricSection) -> str | None:
        if section.status != "ok":
            return None  # missing/denied không có số để đối chiếu
        try:
            fresh = _figures(section.metric, _fresh_rows(self.db_dir, section.source_query))
        except Exception as exc:  # noqa: BLE001 - mọi lỗi đọc nguồn đều là "không đối chiếu được"
            return f"không đối chiếu được với nguồn ({type(exc).__name__})"
        wrong = sorted(k for k, v in fresh.items() if section.data.get(k) != v)
        return f"lệch nguồn ở: {', '.join(wrong)}" if wrong else None

    def __call__(self, report: WeeklyReport) -> dict[str, str]:
        found = {s.metric: self.check_section(s) for s in report.sections}
        return {m: why for m, why in found.items() if why}
