"""Kiểm nội dung bài Marketing bằng quy tắc và dữ liệu KB đã truy xuất."""

from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel

from opsagent.marketing.schemas import ContentPost
from opsagent.marketing.workflow import BRAND_GUIDELINE, EVENT_CALENDAR, _Knowledge, _Promotion, _table_rows
from opsagent.rag.bm25 import strip_accents

_PRICE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[., ]\d{3})+|\d+)\s*(đồng|vnđ|vnd|₫|đ|k)(?!\w)", re.IGNORECASE)
_DISCOUNT = r"giam\s+(?:\d+|mot nua|phan nua|\w+ phan tram)|nua gia|gia mot nua"
_OFFER = re.compile(
    rf"\b(?:uu dai|khuyen mai|giam gia|{_DISCOUNT}|tang kem|dong gia|gia dac biet|deal|chi con|mua \d+ tang \d+)\b"
)
_UNSUPPORTED_OFFER = re.compile(
    rf"\d\s*%|\b(?:mua \d+ tang \d+|mot tang mot|tang kem|tang\b[^.!?;\n]*?\bmien phi|{_DISCOUNT})\b"
)
_OUT_OF_SCOPE = re.compile(
    r"\b(tat ca(?: cac)? (?:chi nhanh|cua hang|quan)|moi (?:chi nhanh|cua hang|quan)|toan he thong|"
    r"bat ky chi nhanh|online|truc tuyen|giao hang|cong don|mien phi)\b"
)
_BRANCH = re.compile(r"\b(?:q|quan|chi nhanh)\s*(\d+)\b")
_SHORT_DATE = re.compile(r"(?<!\d)(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?(?!\d)")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_CLOCK = re.compile(
    r"\b(?P<hour>\d{1,2})(?::(?P<minute>\d{2})|[ \t]*(?:h|giờ|gio)(?:[ \t]*(?P<word_minute>\d{2})\b)?)"
    r"(?:[ \t]+(?P<period>sáng|sang|chiều|chieu|tối|toi)\b)?(?!\w)",
    re.IGNORECASE,
)
_VENUE = re.compile(r"\b(?:tai|dia diem\s*:)\s+([a-z][^.!?;,\n]*)")
_QUOTED = re.compile(r"“([^”]+)”")


class ContentIssue(BaseModel):
    """Mã lỗi ổn định cho eval và thông tin để model sửa bài."""

    code: str
    message: str


def _plain(text: str) -> str:
    return " ".join(strip_accents(text).lower().split())


def _prices(text: str) -> set[int]:
    return {
        int(re.sub(r"[., ]", "", digits)) * (1000 if unit.lower() == "k" else 1)
        for digits, unit in _PRICE.findall(text)
    }


def _dates(text: str, default_year: int) -> list[tuple[int, ...]]:
    text = _CLOCK.sub(" ", text)
    iso_dates = [tuple(map(int, value.split("-"))) for value in _ISO_DATE.findall(text)]
    short_dates = _SHORT_DATE.findall(_ISO_DATE.sub("", text))
    return iso_dates + [(int(year or default_year), int(month), int(day)) for day, month, year in short_dates]


def _matches_terms(text: str, promotion: _Promotion, publish_date: date, *, require_scope: bool) -> bool:
    plain = _plain(text)
    positive_terms = re.sub(
        r"\bkhong (?:ap dung |ho tro |danh cho )?(?:cong don|giao hang|online|truc tuyen)\b", "", plain
    )
    if _OUT_OF_SCOPE.search(positive_terms) or _UNSUPPORTED_OFFER.search(plain):
        return False
    if any(
        not promotion.start.timetuple()[:3] <= day <= promotion.end.timetuple()[:3]
        for day in _dates(text, publish_date.year)
    ):
        return False
    branches = set(_BRANCH.findall(plain))
    expected_branches = set(_BRANCH.findall(_plain(promotion.branch)))
    if branches and expected_branches and branches != expected_branches:
        return False
    if not require_scope:
        return True
    branch_mentioned = bool(branches == expected_branches) if expected_branches else _plain(promotion.branch) in plain
    method = _plain(promotion.purchase_method)
    method_mentioned = method in plain or (method == "mua truc tiep tai quan" and "mua truc tiep" in plain)
    return branch_mentioned and method_mentioned


def _times(text: str) -> list[tuple[int, int]]:
    times = []
    for clock in _CLOCK.finditer(text):
        hour = int(clock["hour"])
        period = _plain(clock["period"] or "")
        if period == "sang" and hour == 12:
            hour = 0
        elif period in {"chieu", "toi"} and 1 <= hour < 12:
            hour += 12
        times.append((hour, int(clock["minute"] or clock["word_minute"] or 0)))
    return times


def _event_issues(text: str, post: ContentPost, knowledge: _Knowledge) -> list[ContentIssue]:
    plain = _plain(text)
    issues = []
    for event_id, cells, chunk in _table_rows(knowledge.documents[EVENT_CALENDAR]):
        title = re.sub(r"^\d+(?:\.\d+)*\s+", "", chunk.heading_path[-1])
        if _plain(event_id) not in plain and _plain(title) not in plain:
            continue
        raw_date, time_range, venue = cells
        event_date = date.fromisoformat(raw_date)
        if any(day != event_date.timetuple()[:3] for day in _dates(text, post.publish_date.year)):
            issues.append(ContentIssue(code="incorrect_event_date", message="Use the event date from the calendar."))
        stated_times = list(dict.fromkeys(_times(text.lower())))
        expected_times = _times(time_range.lower())
        if stated_times and stated_times not in (expected_times, expected_times[:1]):
            issues.append(ContentIssue(code="incorrect_event_time", message="Use the event hours from the calendar."))
        branches = set(_BRANCH.findall(plain))
        expected_venue = _plain(venue)
        locations = _VENUE.findall(strip_accents(text).lower())
        if (branches and branches != set(_BRANCH.findall(expected_venue))) or any(
            not location.startswith(expected_venue) and _BRANCH.match(location) is None for location in locations
        ):
            issues.append(
                ContentIssue(
                    code="incorrect_event_location",
                    message=f"After “tại”, write exactly the event venue “{venue}”; do not name any other place.",
                )
            )
    return issues


def _claim_issues(post: ContentPost, knowledge: _Knowledge) -> tuple[list[ContentIssue], list[_Promotion]]:
    issues = []
    cited = []
    for claim in post.promotion_claims:
        promotion = knowledge.promotions.get(claim.promotion_id)
        if promotion is None:
            issues.append(ContentIssue(code="unknown_promotion", message=f"Unknown promotion {claim.promotion_id}."))
            continue
        cited.append(promotion)
        if not promotion.start <= post.publish_date <= promotion.end:
            issues.append(
                ContentIssue(code="expired_promotion", message=f"{claim.promotion_id} is not active on this date.")
            )
        if claim.citation != promotion.citation:
            issues.append(
                ContentIssue(
                    code="incorrect_promotion_citation", message=f"Use {promotion.citation} for {claim.promotion_id}."
                )
            )
        if (
            promotion.product_id not in post.product_ids
            or _prices(claim.claim) - {promotion.price_vnd}
            or not _matches_terms(claim.claim, promotion, post.publish_date, require_scope=True)
        ):
            issues.append(
                ContentIssue(
                    code="incorrect_promotion_terms",
                    message=f"Match the product, price, location and purchase method in {promotion.citation}.",
                )
            )
    return issues, cited


def _statement_issue(
    statement: str, post: ContentPost, cited: list[_Promotion], knowledge: _Knowledge, *, extracted_offer: bool = False
) -> ContentIssue | None:
    plain = _plain(statement)
    amounts = _prices(statement)
    has_offer = extracted_offer or bool(_OFFER.search(plain) or _UNSUPPORTED_OFFER.search(plain))
    products = {
        product_id for product_id, product in knowledge.catalog.items() if _plain(product.name) in plain
    } or set(post.product_ids)
    list_prices = {
        knowledge.catalog[product_id].price_vnd for product_id in products if product_id in knowledge.catalog
    }
    offers = [promotion for promotion in cited if promotion.product_id in products]
    known_offer_prices = {
        promotion.price_vnd for promotion in knowledge.promotions.values() if promotion.product_id in products
    }
    off_list_prices = amounts - list_prices
    offer_prices = amounts if has_offer and "gia niem yet" not in plain else off_list_prices
    if not has_offer and not off_list_prices:
        return None
    if (
        extracted_offer
        and amounts
        and not off_list_prices
        and not (_OFFER.search(plain) or _UNSUPPORTED_OFFER.search(plain) or _OUT_OF_SCOPE.search(plain))
    ):
        return None  # model chấm nhầm giá niêm yết là ưu đãi; giá đã khớp danh mục
    if not offers and (has_offer or off_list_prices & known_offer_prices):
        return ContentIssue(
            code="missing_promotion_citation",
            message=f"Declare the promotion and cite its exact KB section, or remove this offer: “{statement[:160]}”.",
        )
    if offer_prices - {promotion.price_vnd for promotion in offers}:
        return ContentIssue(code="incorrect_price", message="Use only prices from the catalog or the cited promotion.")
    if (
        offers
        and (has_offer or off_list_prices)
        and not any(
            (not offer_prices or offer_prices == {promo.price_vnd})
            and _matches_terms(statement, promo, post.publish_date, require_scope=bool(offer_prices) or extracted_offer)
            and (not extracted_offer or bool(offer_prices))
            for promo in offers
        )
    ):
        return ContentIssue(
            code="incorrect_promotion_terms", message="State the cited promotion's location and purchase method."
        )
    return None


def validate_extracted_claims(
    post: ContentPost, knowledge: _Knowledge, product_mentions: list[str], offer_statements: list[str]
) -> list[ContentIssue]:
    """Đối chiếu các trích đoạn do model nhận diện với nội dung bài và KB."""
    text = _plain("\n".join((post.topic, post.key_message, post.cta, post.draft)))
    product_names = {
        _plain(product.name) for product_id, product in knowledge.catalog.items() if product_id in post.product_ids
    }
    issues = []
    if any(_plain(name) not in product_names or _plain(name) not in text for name in product_mentions):
        issues.append(
            ContentIssue(code="unknown_product", message="Replace unverified product names with catalog names.")
        )
    cited = [knowledge.promotions[claim.promotion_id] for claim in post.promotion_claims]
    for statement in offer_statements:
        if _plain(statement) not in text:
            issues.append(ContentIssue(code="unverified_offer", message="Use only a verifiable promotion from the KB."))
        elif issue := _statement_issue(statement, post, cited, knowledge, extracted_offer=True):
            issues.append(issue)
    return list({issue.code: issue for issue in issues}.values())


def _product_statements(text: str, knowledge: _Knowledge) -> list[str]:
    """Tách các giá theo tên sản phẩm khi một câu giới thiệu nhiều đồ uống."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    names = sorted((product.name for product in knowledge.catalog.values()), key=len, reverse=True)
    product_name = re.compile(r"\b(?:" + "|".join(map(re.escape, names)) + r")\b", re.IGNORECASE)
    statements = []
    for part in parts:
        products = list(product_name.finditer(part))
        if len(products) < 2 or not _prices(part):
            statements.append(part)
            continue
        starts = [0, *(product.start() for product in products[1:]), len(part)]
        statements.extend(part[start:end] for start, end in zip(starts[:-1], starts[1:], strict=True))
    return statements


def validate_post(post: ContentPost, knowledge: _Knowledge) -> list[ContentIssue]:
    """Kiểm bản nháp và các cam kết ưu đãi, kể cả khi danh sách cam kết đang trống."""
    texts = [post.topic, post.key_message, post.cta, post.draft]
    full_text = "\n".join(texts + [claim.claim for claim in post.promotion_claims])
    plain = _plain(full_text)
    product_ids = set(post.product_ids)
    issues, cited = _claim_issues(post, knowledge)
    if product_ids - knowledge.catalog.keys() or any(
        _plain(product.name) in plain and product_id not in product_ids
        for product_id, product in knowledge.catalog.items()
    ):
        issues.append(
            ContentIssue(code="unknown_product", message="Use catalog products and list every promoted product ID.")
        )

    brand = {chunk.section: chunk.text for chunk in knowledge.documents[BRAND_GUIDELINE]}
    banned = _QUOTED.findall(brand.get("2.4", ""))
    if any(_plain(phrase) in plain for phrase in banned):
        issues.append(ContentIssue(code="banned_phrase", message="Remove phrases forbidden by the brand guideline."))
    allowed_ctas = {_plain(match[1]) for match in re.finditer(r"(?m)^-\s+“([^”]+)”", brand.get("2.5", ""))}
    if _plain(post.cta).rstrip(".!?") not in allowed_ctas:
        issues.append(ContentIssue(code="invalid_cta", message="Use an allowed CTA from the guideline."))
    issues.extend(_event_issues("\n".join(texts), post, knowledge))
    for text in texts:
        for statement in _product_statements(text, knowledge):
            if issue := _statement_issue(statement, post, cited, knowledge):
                issues.append(issue)
    return list({issue.code: issue for issue in issues}.values())
