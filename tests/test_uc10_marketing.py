"""Kiểm schema lịch và bộ đầu vào có nhãn cho UC-10."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from opsagent.marketing.schemas import ContentPlan
from opsagent.rag.chunker import chunk_document
from opsagent.rag.citations import find_citations, resolve
from opsagent.rag.loader import load_kb

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def valid_post():
    return {
        "publish_date": "2026-12-21",
        "publish_time": "08:30",
        "channel": "facebook",
        "topic": "Cà phê sữa cuối năm",
        "product_ids": ["drink_milk"],
        "key_message": "Ưu đãi Cà phê sữa tại Q1",
        "cta": "Ghé Gỗ Mộc hôm nay",
        "draft": "Cà phê sữa 30.000 đồng mỗi ly khi mua trực tiếp tại quán Q1.",
        "promotion_claims": [
            {
                "promotion_id": "PROMO-DEC-MILK",
                "claim": "Cà phê sữa 30.000 đồng mỗi ly khi mua trực tiếp tại quán Q1.",
                "citation": "[mkt-03-lich-khuyen-mai §1.1]",
            }
        ],
    }


def test_content_plan_allows_same_time_on_different_channels(valid_post):
    plan = ContentPlan.model_validate(
        {"month": "2026-12", "posts": [valid_post, {**valid_post, "channel": "instagram"}]}
    )
    assert len(plan.posts) == 2


@pytest.mark.parametrize("publish_time", ["08:30+07:00", "08:30:15"])
def test_content_plan_requires_local_time_at_minute_precision(valid_post, publish_time):
    valid_post["publish_time"] = publish_time
    with pytest.raises(ValidationError, match="minute precision"):
        ContentPlan.model_validate({"month": "2026-12", "posts": [valid_post]})


def test_explicit_promotion_claim_requires_a_citation(valid_post):
    del valid_post["promotion_claims"][0]["citation"]
    with pytest.raises(ValidationError, match="citation"):
        ContentPlan.model_validate({"month": "2026-12", "posts": [valid_post]})


def test_labeled_bad_posts_match_schema_stage_and_kb_references():
    cases = yaml.safe_load((ROOT / "data/marketing/labeled_bad_posts.yaml").read_text(encoding="utf-8"))
    assert len(cases) == len({case["id"] for case in cases}) == len({case["expected_error"] for case in cases}) == 10
    chunks = [
        chunk for doc in load_kb(ROOT / "data/kb") if doc.department == "marketing" for chunk in chunk_document(doc)
    ]
    schema_errors = {
        "outside_requested_month": "within the requested month",
        "duplicate_channel_slot": "unique within each channel",
    }
    for case in cases:
        if case["expected_stage"] == "schema":
            with pytest.raises(ValidationError, match=schema_errors[case["expected_error"]]):
                ContentPlan.model_validate(case["input"])
        else:
            assert case["expected_stage"] == "content"
            ContentPlan.model_validate(case["input"])
            refs = find_citations(case["evidence_ref"])
            assert len(refs) == 1 and resolve(refs[0], chunks), case["id"]
