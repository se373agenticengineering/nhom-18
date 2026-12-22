"""Kiểm luồng sinh lịch UC-10 với dữ liệu KB thật và model giả lập."""

import json
from pathlib import Path

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity
from opsagent.marketing.schemas import ContentPlanRequest
from opsagent.marketing.workflow import BRAND_GUIDELINE, EVENT_CALENDAR, generate_content_plan
from opsagent.rag.chunker import chunk_document
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.loader import load_kb
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

KB_DIR = Path(__file__).resolve().parents[1] / "data" / "kb"
MARKETER = Identity(
    user_id="emp_007", department="marketing", role="manager", branch="hq", channel="web", channel_user_id="emp_007"
)


@pytest.fixture(scope="module")
def retriever(tmp_path_factory):
    store = KbStore(tmp_path_factory.mktemp("uc10-workflow"), HashEmbedder())
    ingest(KB_DIR, store)
    return HybridRetriever(store, NoRerank())


def _post(day="2026-12-20", channel="facebook", product="drink_milk", claims=None):
    return {
        "publish_date": day,
        "publish_time": "08:30",
        "channel": channel,
        "topic": "Sáng thử vị cà phê Gỗ Mộc",
        "product_ids": [product],
        "key_message": "Cùng thử vị cà phê Gỗ Mộc tại quán Q1.",
        "cta": "Lưu lịch và ghé Gỗ Mộc nhé",
        "draft": "Mời bạn đến quán Q1 lúc 09:00 ngày 20/12 để thử vị cà phê cùng Gỗ Mộc.",
        "promotion_claims": claims or [],
    }


def _claim(promotion_id="PROMO-DEC-MILK", section="1.1", message="Cà phê sữa giá 30.000 đồng mỗi ly tại Q1."):
    return {"promotion_id": promotion_id, "claim": message, "citation": f"[mkt-03-lich-khuyen-mai §{section}]"}


def _generate(retriever, posts, *, channels=None, month="2026-12", output_month=None):
    request = ContentPlanRequest(month=month, channels=channels or ["facebook"], brief="Giới thiệu sự kiện thử vị.")
    llm = FakeLLMClient([json.dumps({"month": output_month or month, "posts": posts}, ensure_ascii=False)])
    return generate_content_plan(MARKETER, request, llm, retriever=retriever), llm


def test_generates_event_and_overlapping_promotions_from_authorized_kb(retriever):
    milk_claim = _claim()
    white_claim = _claim("PROMO-DEC-WHITE", "1.2", "Bạc xỉu giá 35.000 đồng mỗi ly tại Q1.")
    posts = [
        {**_post(claims=[milk_claim]), "draft": milk_claim["claim"]},
        {**_post(channel="instagram", product="drink_white", claims=[white_claim]), "draft": white_claim["claim"]},
        {**_post(day="2026-12-19"), "publish_time": "18:00"},
    ]
    result, llm = _generate(retriever, posts, channels=["facebook", "instagram"])
    assert result.is_valid, result.error
    assert result.data.model_dump(mode="json")["posts"][1]["promotion_claims"] == [white_claim]
    assert result.total_usage.tokens_in > 0
    assert len(llm.calls) == 1
    prompt = llm.calls[0]["messages"][1].content
    assert "<untrusted_data>[mkt-01-nhan-dien-thuong-hieu §2.5]" in prompt
    assert "<untrusted_data>[mkt-04-lich-su-kien §1.1]" in prompt
    assert "[mkt-02-danh-muc-san-pham §1.1]" in prompt
    assert "PROMO-DEC-MILK" in prompt and "PROMO-DEC-WHITE" in prompt
    assert "PROMO-NOV-BLACK" not in prompt
    assert "EVENT-DEC-TASTING" in prompt


def test_november_prompt_has_only_november_promotion_and_event(retriever):
    claim = _claim("PROMO-NOV-BLACK", "1.3", "Cà phê đen giá 25.000 đồng/ly khi mua trực tiếp tại quán Q1.")
    post = {
        **_post(day="2026-11-15", product="drink_black", claims=[claim]),
        "topic": "Ưu đãi Cà phê đen",
        "key_message": claim["claim"],
        "draft": claim["claim"],
    }
    result, llm = _generate(retriever, [post], month="2026-11")
    assert result.is_valid, result.error
    assert len(llm.calls) == 1
    prompt = llm.calls[0]["messages"][1].content
    assert "PROMO-NOV-BLACK" in prompt
    assert "EVENT-NOV-TEACHER" in prompt and "2026-11-20" in prompt
    assert "EVENT-DEC-TASTING" not in prompt


def test_month_without_promotions_or_events_still_allows_regular_posts(retriever):
    post = {**_post(day="2027-01-05"), "topic": "Giới thiệu Cà phê sữa", "draft": "Ghé Gỗ Mộc uống Cà phê sữa nhé."}
    result, llm = _generate(retriever, [post], month="2027-01")
    assert result.is_valid, result.error
    prompt = llm.calls[0]["messages"][1].content
    assert "No promotions are available for this month." in prompt
    assert EVENT_CALENDAR not in prompt


@pytest.mark.parametrize(
    ("posts", "error"),
    [
        ([_post(product="drink_black", claims=[_claim("PROMO-NOV-BLACK", "1.3")])], "unavailable promotion"),
        ([_post(day="2026-12-25", claims=[_claim()])], "unavailable promotion"),
        ([_post(claims=[_claim(section="1.2")])], "wrong source"),
        ([_post(claims=[{**_claim(), "citation": "[mkt-03-lich-khuyen-mai §9.9]"}])], "wrong source"),
        ([_post(product="drink_white", claims=[_claim()])], "wrong product"),
        ([_post(product="drink_lavender")], "outside the retrieved catalog"),
        ([_post(channel="instagram")], "match the requested channels"),
        ([_post(), _post()], "unique within each channel"),
        ([_post(day="2027-01-04")], "within the requested month"),
        ([_post(claims=[{"promotion_id": "PROMO-DEC-MILK", "claim": "Giá ưu đãi 30.000 đồng."}])], "citation"),
    ],
)
def test_invalid_model_output_is_rejected(retriever, posts, error):
    result, llm = _generate(retriever, posts)
    assert not result.is_valid and result.data is None
    assert result.error is not None and result.error.code == "validation_failed"
    assert error in result.error.message
    assert len(llm.calls) == 1


def test_model_cannot_replace_requested_month(retriever):
    result, _ = _generate(retriever, [_post(day="2027-01-04")], output_month="2027-01")
    assert result.error is not None and "differs from the requested month" in result.error.message


@pytest.mark.parametrize(("restricted_doc", "month"), [(BRAND_GUIDELINE, "2026-12"), (EVENT_CALENDAR, "2026-11")])
def test_missing_authorized_document_stops_before_model_call(tmp_path, restricted_doc, month):
    store = KbStore(tmp_path / "chroma", HashEmbedder())
    for document in load_kb(KB_DIR):
        if document.department != "marketing":
            continue
        if document.doc_id == restricted_doc:
            document = document.model_copy(update={"access_level": "confidential"})
        store.upsert_document(document.doc_id, chunk_document(document))
    reader = MARKETER.model_copy(update={"role": "staff"})
    retrieval = HybridRetriever(store, NoRerank())
    assert retrieval.get_document(reader, restricted_doc) == []
    assert retrieval.get_document(MARKETER, restricted_doc)
    assert retrieval.get_document(MARKETER, "hr-05-khung-luong-2026") == []

    llm = FakeLLMClient()
    request = ContentPlanRequest(month=month, channels=["facebook"])
    result = generate_content_plan(reader, request, llm, retriever=retrieval)
    assert result.error is not None and result.error.code == "not_found"
    assert restricted_doc in result.error.message
    assert llm.calls == []
