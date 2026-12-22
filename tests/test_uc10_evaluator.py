"""Kiểm validator, rubric và vòng viết lại với fixture có nhãn của UC-10."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity
from opsagent.marketing.evaluator import generate_reviewed_content_plan
from opsagent.marketing.schemas import ContentPlan, ContentPlanRequest, ContentPost
from opsagent.marketing.validator import validate_post
from opsagent.marketing.workflow import _Knowledge, _load_knowledge
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

ROOT = Path(__file__).resolve().parents[1]
CASES = yaml.safe_load((ROOT / "data/marketing/labeled_bad_posts.yaml").read_text(encoding="utf-8"))
IDENTITY = Identity(
    user_id="emp_007", department="marketing", role="manager", branch="hq", channel="web", channel_user_id="emp_007"
)
REQUEST = ContentPlanRequest(month="2026-12", channels=["facebook"])
PASSED_JUDGE = json.dumps(
    {"voice": True, "clarity": True, "cta": True, "feedback": "Pass.", "product_mentions": [], "offer_statements": []}
)


@pytest.fixture(scope="module")
def retrieval(tmp_path_factory):
    store = KbStore(tmp_path_factory.mktemp("uc10-evaluator"), HashEmbedder())
    ingest(ROOT / "data/kb", store)
    return HybridRetriever(store, NoRerank())


@pytest.fixture(scope="module")
def knowledge(retrieval):
    evidence = _load_knowledge(IDENTITY, REQUEST, retrieval)
    assert isinstance(evidence, _Knowledge)
    return evidence


@pytest.fixture
def post():
    return {
        "publish_date": "2026-12-21",
        "publish_time": "08:30",
        "channel": "facebook",
        "topic": "Giới thiệu menu",
        "product_ids": ["drink_milk"],
        "key_message": "Cà phê sữa Gỗ Mộc",
        "cta": "Ghé Gỗ Mộc hôm nay",
        "draft": "Cà phê sữa giá 35.000 đồng mỗi ly. Ghé Gỗ Mộc hôm nay nhé.",
        "promotion_claims": [],
    }


def _plan(*posts):
    return json.dumps({"month": "2026-12", "posts": posts}, ensure_ascii=False)


def _review(retrieval, responses, judge_responses):
    writer = FakeLLMClient(responses)
    judge = FakeLLMClient(judge_responses)
    result = generate_reviewed_content_plan(IDENTITY, REQUEST, writer, judge_llm=judge, retriever=retrieval)
    return result, writer, judge


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_detects_each_labeled_error(knowledge, case):
    if case["expected_stage"] == "schema":
        errors = {
            "outside_requested_month": "within the requested month",
            "duplicate_channel_slot": "unique within each channel",
        }
        with pytest.raises(ValidationError, match=errors[case["expected_error"]]):
            ContentPlan.model_validate(case["input"])
        return
    plan = ContentPlan.model_validate(case["input"])
    assert case["expected_error"] in {issue.code for post in plan.posts for issue in validate_post(post, knowledge)}


def test_promotion_with_matching_product_price_branch_and_citation_passes(knowledge, post):
    statement = "Cà phê sữa giá ưu đãi 30.000 đ khi mua trực tiếp tại quán Q1."
    post["draft"] = statement + " Ghé Gỗ Mộc hôm nay nhé."
    post["promotion_claims"] = [
        {"promotion_id": "PROMO-DEC-MILK", "claim": statement, "citation": "[mkt-03-lich-khuyen-mai §1.1]"}
    ]
    assert validate_post(ContentPost.model_validate(post), knowledge) == []
    post["draft"] = "Cà phê sữa giảm 50% tại quán Q1. Ghé Gỗ Mộc hôm nay nhé."
    assert "incorrect_promotion_terms" in {
        issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)
    }
    post["draft"] = statement.removesuffix(".") + " đến 31/12. Ghé Gỗ Mộc hôm nay nhé."
    assert "incorrect_promotion_terms" in {
        issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)
    }
    post["draft"] = statement.replace("30.000", "35.000")
    assert "incorrect_price" in {issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)}


def test_prices_are_checked_per_product(knowledge, post):
    post["product_ids"] = ["drink_milk", "drink_black"]
    post["draft"] = "Cà phê sữa 29k, Cà phê đen 35k. Ghé Gỗ Mộc hôm nay nhé."
    assert "incorrect_price" in {issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)}
    post["draft"] = "Cà phê sữa 35k, Cà phê đen 29k. Ghé Gỗ Mộc hôm nay nhé."
    assert validate_post(ContentPost.model_validate(post), knowledge) == []


def test_rewrites_only_failing_post_and_keeps_accepted_post(retrieval, post):
    bad = {**post, "publish_time": "12:30", "draft": "Cà phê sữa giá 32.000 đ. Ghé Gỗ Mộc hôm nay nhé."}
    fixed = {**bad, "draft": post["draft"]}
    result, writer, judge = _review(retrieval, [_plan(post, bad), json.dumps(fixed)], [PASSED_JUDGE, PASSED_JUDGE])
    assert result.status == "ready_for_approval", result
    assert result.rewrite_rounds == 1
    assert len(writer.calls) == len(judge.calls) == 2
    assert result.usage.tokens_in == 400
    assert result.draft is not None
    assert result.draft.posts == [ContentPost.model_validate(post), ContentPost.model_validate(fixed)]


def test_brand_rubric_can_require_a_rewrite(retrieval, post):
    weak = {**post, "draft": "Thông báo: Cà phê sữa giá 35.000 đ. Ghé Gỗ Mộc hôm nay."}
    brand_failed = json.dumps({**json.loads(PASSED_JUDGE), "voice": False, "feedback": "Use a warmer voice."})
    result, writer, judge = _review(retrieval, [_plan(weak), json.dumps(post)], [brand_failed, PASSED_JUDGE])
    assert result.status == "ready_for_approval"
    assert result.rewrite_rounds == 1
    assert "brand_voice" in writer.calls[-1]["messages"][-1].content
    assert "<untrusted_data>" in judge.calls[0]["messages"][-1].content


def test_rewrite_cannot_move_the_slot_and_stops_after_two_rounds(retrieval, post):
    bad = {**post, "draft": "Cà phê sữa giá 32.000 đ. Ghé Gỗ Mộc hôm nay nhé."}
    moved = {**post, "publish_time": "19:00"}
    result, writer, judge = _review(retrieval, [_plan(bad), json.dumps(moved), json.dumps(bad)], [])
    assert result.status == "needs_review"
    assert result.rewrite_rounds == 2 and len(writer.calls) == 3
    assert len(judge.calls) == 0
    assert "rewrite_changed_slot" in writer.calls[-1]["messages"][-1].content
    assert result.draft is not None and result.draft.posts == [ContentPost.model_validate(bad)]
    assert {issue.code for issue in result.reviews[0].issues} == {"incorrect_price"}


def test_invalid_judge_result_never_marks_plan_ready(retrieval, post):
    malformed = '{"voice":"true","clarity":true,"cta":true,"feedback":"Pass"}'
    result, writer, judge = _review(retrieval, [_plan(post)], [malformed])
    assert result.status == "needs_review"
    assert result.rewrite_rounds == 0 and len(writer.calls) == 1
    assert len(judge.calls) == 2  # chấm lại đúng một lần, vẫn hỏng thì giữ needs_review
    assert result.reviews[0].issues[0].code == "judge_unavailable"


@pytest.mark.parametrize(
    ("hours", "venue", "errors"),
    [
        ("09:00–11:00", "quán Gỗ Mộc Q1", set()),
        ("15:00–17:00", "quán Gỗ Mộc Q1", {"incorrect_event_time"}),
        ("09:00–11:00", "quán Gỗ Mộc Q3", {"incorrect_event_location"}),
    ],
)
def test_validates_event_hours_and_venue_on_correct_date(knowledge, post, hours, venue, errors):
    post["topic"] = "Sáng thử vị cà phê Gỗ Mộc"
    post["draft"] = f"Hẹn gặp bạn 20/12/2026, {hours} tại {venue}. Ghé Gỗ Mộc hôm nay nhé."
    assert {issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)} == errors


@pytest.mark.parametrize(
    ("hours", "errors"),
    [
        ("9 giờ", set()),
        ("9 giờ sáng", set()),
        ("9 gio sang", set()),
        ("10 giờ", {"incorrect_event_time"}),
        ("3 giờ chiều", {"incorrect_event_time"}),
        ("8 giờ tối", {"incorrect_event_time"}),
        ("09:00-11:00", set()),
        ("9h-11h", set()),
        ("09:00–11:00", set()),
    ],
)
def test_checks_event_time_without_mistaking_a_range_for_a_date(knowledge, post, hours, errors):
    post["topic"] = "Sáng thử vị cà phê Gỗ Mộc"
    post["draft"] = f"Hẹn bạn ngày 20/12 lúc {hours} tại Quán Gỗ Mộc Q1. Ghé Gỗ Mộc hôm nay nhé."
    assert {issue.code for issue in validate_post(ContentPost.model_validate(post), knowledge)} == errors


@pytest.mark.parametrize("offer", ["Mua một tặng một ly cà phê sữa", "Tặng miễn phí cà phê sữa"])
def test_blocks_unsupported_offer_without_judge_extraction(retrieval, post, offer):
    bad = {**post, "draft": f"{offer}. Ghé Gỗ Mộc hôm nay nhé."}
    result, writer, judge = _review(retrieval, [_plan(bad), json.dumps(bad), json.dumps(bad)], [PASSED_JUDGE])
    assert not judge.calls
    assert result.status == "needs_review"
    assert result.rewrite_rounds == 2
    assert "missing_promotion_citation" in writer.calls[1]["messages"][-1].content
    assert {issue.code for issue in result.reviews[0].issues} == {"missing_promotion_citation"}


def test_rewrites_unknown_product_extracted_from_visible_copy(retrieval, post):
    bad = {**post, "draft": "Mời bạn thử Matcha xoài. Ghé Gỗ Mộc hôm nay nhé."}
    judge_bad = json.dumps({**json.loads(PASSED_JUDGE), "product_mentions": ["Matcha xoài"]})
    judge_fixed = json.dumps({**json.loads(PASSED_JUDGE), "product_mentions": ["Cà phê sữa"]})
    result, writer, judge = _review(retrieval, [_plan(bad), json.dumps(post)], [judge_bad, judge_fixed])
    assert result.status == "ready_for_approval"
    assert result.rewrite_rounds == 1 and len(judge.calls) == 2
    assert "unknown_product" in writer.calls[-1]["messages"][-1].content
    assert result.draft.posts == [ContentPost.model_validate(post)]


def test_promotion_written_in_words_without_claim_stays_blocked_after_two_rounds(retrieval, post):
    bad = {
        **post,
        "product_ids": ["drink_black"],
        "key_message": "Cà phê đen Gỗ Mộc",
        "draft": "Giảm một nửa khi mua cà phê đen. Ghé Gỗ Mộc hôm nay nhé.",
    }
    result, writer, judge = _review(retrieval, [_plan(bad), json.dumps(bad), json.dumps(bad)], [])
    assert result.status == "needs_review"
    assert result.rewrite_rounds == 2 and len(writer.calls) == 3 and not judge.calls
    assert {issue.code for issue in result.reviews[0].issues} == {"missing_promotion_citation"}


def test_validates_extracted_offer_against_cited_promotion(retrieval, post):
    statement = "Cà phê sữa giá ưu đãi 30.000 đ khi mua trực tiếp tại quán Q1."
    post["draft"] = statement + " Ghé Gỗ Mộc hôm nay nhé."
    post["promotion_claims"] = [
        {"promotion_id": "PROMO-DEC-MILK", "claim": statement, "citation": "[mkt-03-lich-khuyen-mai §1.1]"}
    ]
    judge_result = json.dumps(
        {**json.loads(PASSED_JUDGE), "product_mentions": ["Cà phê sữa"], "offer_statements": [statement]}
    )
    result, _, _ = _review(retrieval, [_plan(post)], [judge_result])
    assert result.status == "ready_for_approval" and result.rewrite_rounds == 0
