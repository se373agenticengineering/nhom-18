"""Đổi tên khách và tên sản phẩm trong câu chat thành mã CRM và SKU; không chắc thì trả danh sách để hỏi lại."""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

from opsagent.sales.crm import normalize_name

# Từ xưng hô và từ chung trong tên quán: không giúp phân biệt khách này với khách khác
_CUSTOMER_STOPWORDS = frozenset(
    "quan chi anh co chu bac em ban ben o tai cua hang khach dai ly cong ty tnhh ca phe cafe coffee tiem".split()
)
_WEIGHT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g)\b", re.IGNORECASE)
_GRAMS = {"kg": 1000, "ký": 1000, "ky": 1000, "kilogram": 1000, "g": 1, "gr": 1, "gram": 1}
_PACK_UNITS = frozenset({"", "goi", "tui", "bich", "hop", "don vi", "cai", "phan"})
MAX_OPTIONS = 5


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", normalize_name(str(text or ""))))


def rank_customers(rows: Iterable[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Khách có tên gần với `text` nhất, kèm `match` từ 0 đến 1; bỏ qua dấu và từ xưng hô."""
    wanted = _tokens(text) - _CUSTOMER_STOPWORDS or _tokens(text)
    if not wanted:
        return []
    ranked = []
    for row in rows:
        score = len(wanted & _tokens(row["name"])) / len(wanted)
        if score >= 1 / 3:
            ranked.append(dict(row) | {"match": round(score, 3)})
    return sorted(ranked, key=lambda r: (-r["match"], r["customer_id"]))


def pick_customer(ranked: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """`(khách, [])` khi chỉ một khách khớp rõ; `(None, danh sách)` khi cần người dùng chọn."""
    if not ranked:
        return None, []
    best = [r for r in ranked if r["match"] == ranked[0]["match"]]
    if len(best) == 1 and best[0]["match"] > 0.5:
        return best[0], []
    return None, ranked[:MAX_OPTIONS]


def pick_product(prices: dict[str, dict[str, Any]], text: str) -> tuple[str | None, list[str]]:
    """SKU khớp duy nhất, hoặc các SKU gần đúng để hỏi lại."""
    raw = str(text or "").strip()
    if raw.upper() in prices:
        return raw.upper(), []
    wanted = _tokens(_WEIGHT.sub(" ", raw))
    if not wanted:
        return None, list(prices)[:MAX_OPTIONS]
    names = {sku: _tokens(_WEIGHT.sub(" ", item["name"])) for sku, item in prices.items()}
    exact = [sku for sku, name in names.items() if name == wanted]
    if len(exact) == 1:
        return exact[0], []
    full = [sku for sku, name in names.items() if wanted <= name]
    if len(full) == 1:
        return full[0], []
    near = full or sorted((sku for sku in names if wanted & names[sku]), key=lambda sku: -len(wanted & names[sku]))
    return None, (near or list(prices))[:MAX_OPTIONS]


def pack_count(quantity: Any, unit: Any, name: str) -> int | None:
    """Số gói cần bán; đổi kg và g theo khối lượng ghi trong tên sản phẩm. None nếu không chia hết hoặc sai."""
    try:
        amount = Decimal(str(quantity).replace(",", "."))
    except InvalidOperation:
        return None
    label = normalize_name(str(unit or ""))
    grams = _GRAMS.get(label)
    if grams is not None:
        weight = _WEIGHT.search(name)
        if weight is None:
            return None
        amount = amount * grams / (Decimal(weight[1].replace(",", ".")) * _GRAMS[weight[2].lower()])
    elif label not in _PACK_UNITS:
        return None
    return int(amount) if amount.is_finite() and amount > 0 and amount == amount.to_integral_value() else None


def needs_info(question: str, **options: Any) -> dict[str, Any]:
    return {"status": "needs_info", "question": question, **options}
