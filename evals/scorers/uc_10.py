"""Eval ngoại tuyến UC-10 với KB, schema và bộ kiểm nội dung thật."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml
from pydantic import ValidationError

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity
from opsagent.core.trace import Tracer
from opsagent.marketing.evaluator import generate_reviewed_content_plan
from opsagent.marketing.schemas import ContentPlan, ContentPlanRequest, ContentPost
from opsagent.marketing.validator import validate_post
from opsagent.marketing.workflow import _Knowledge, _load_knowledge
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

ROOT = Path(__file__).resolve().parents[2]
JUDGE_PASS = {
    "voice": True,
    "clarity": True,
    "cta": True,
    "feedback": "Meets the brand guideline.",
    "product_mentions": [],
    "offer_statements": [],
}


@cache
def _retriever() -> HybridRetriever:
    store = KbStore(None, HashEmbedder(), collection="uc10_eval")
    ingest(ROOT / "data/kb", store)
    return HybridRetriever(store, NoRerank())


def _labels(raw: dict, knowledge: _Knowledge) -> tuple[str, set[str]]:
    try:
        plan = ContentPlan.model_validate(raw)
    except ValidationError as exc:
        return "schema", {error["type"] for error in exc.errors()}
    return "content", {issue.code for post in plan.posts for issue in validate_post(post, knowledge)}


def _benchmark(labeled: dict, knowledge: _Knowledge, expected: dict) -> dict:
    rows = {}
    for fixture_id, fixture in labeled.items():
        stage, labels = _labels(fixture["input"], knowledge)
        expected_label = fixture["expected_error"]
        correct_stage = stage == fixture["expected_stage"]
        rows[fixture_id] = {
            "expected": expected_label,
            "expected_stage": fixture["expected_stage"],
            "stage": stage,
            "labels": sorted(labels),
            "detected": bool(labels),
            "agrees": correct_stage and labels == {expected_label},
        }
    total = len(rows)
    detection = sum(row["detected"] for row in rows.values()) / total if total else 0.0
    agreement = sum(row["agrees"] for row in rows.values()) / total if total else 0.0
    return {
        "passed": total == expected["labeled_count"]
        and detection >= expected["minimum_rate"]
        and agreement >= expected["minimum_rate"],
        "scores": {"detection_rate": detection, "label_agreement": agreement, "labels": rows},
    }


def _monthly(
    scenario: dict,
    expected: dict,
    request: ContentPlanRequest,
    identity: Identity,
    retriever: HybridRetriever,
    knowledge: _Knowledge,
    tracer: Tracer,
    labeled: dict,
) -> dict:
    original = (
        labeled[scenario["fixture"]]["input"]
        if "fixture" in scenario
        else {"month": request.month, "posts": scenario["posts"]}
    )
    initial_stage, initial_labels = _labels(original, knowledge)
    initial_by_post: dict[int, list[str]] = {}
    responses = [json.dumps(original, ensure_ascii=False)]
    for replacement in scenario.get("rewrites", []):
        responses.append(json.dumps(replacement, ensure_ascii=False))
    writer = FakeLLMClient(responses)
    judge_responses = [json.dumps({**JUDGE_PASS, **response}) for response in scenario.get("judge_assessments", [])]
    with tracer.timed(
        "node",
        "generate_reviewed_content_plan",
        agent="marketing",
        input={"request": request.model_dump(mode="json"), "initial_plan": original, "mode": "offline"},
    ) as span:
        result = generate_reviewed_content_plan(
            identity,
            request,
            writer,
            judge_llm=FakeLLMClient(judge_responses, default_response=json.dumps(JUDGE_PASS)),
            retriever=retriever,
            on_initial_review=initial_by_post.update,
        )
        final_labels = {issue.code for review in result.reviews for issue in review.issues}
        if initial_by_post or initial_stage == "content":
            initial_labels = {label for labels in initial_by_post.values() for label in labels}
        initial_report = {
            "initial_labels": sorted(initial_labels),
            "initial_labels_by_post": {str(number): labels for number, labels in initial_by_post.items()},
        }
        usage = result.usage.model_dump()
        span.set_usage(usage["tokens_in"], usage["tokens_out"], usage["cost_usd"])
        span.set_output({**initial_report, **result.model_dump(mode="json")})

    posts = result.draft.posts if result.draft else []
    contents = "\n".join(post.draft for post in posts)
    promotions = sorted(claim.promotion_id for post in posts for claim in post.promotion_claims)
    prompt = writer.calls[0]["messages"][-1].content if writer.calls else ""
    expected_posts = expected.get("final_posts", scenario.get("rewrites", original["posts"]))
    scores = {
        "initial_labels_match": initial_labels == set(expected.get("initial_labels", [])),
        "initial_labels_by_post_match": "initial_labels_by_post" not in expected
        or initial_report["initial_labels_by_post"]
        == {str(number): sorted(labels) for number, labels in expected["initial_labels_by_post"].items()},
        "final_labels_match": final_labels == set(expected.get("final_labels", [])),
        "status_match": result.status == expected["status"],
        "rewrites_match": result.rewrite_rounds == expected["rewrite_rounds"],
        "posts_match": bool(posts) and posts == [ContentPost.model_validate(post) for post in expected_posts],
        "evidence_match": all(fragment in contents for fragment in expected.get("text", []))
        and promotions == sorted(expected.get("promotions", []))
        and all(fragment in prompt for fragment in expected.get("prompt_includes", []))
        and all(fragment not in prompt for fragment in expected.get("prompt_excludes", [])),
    }
    return {
        "passed": all(scores.values()),
        "scores": {**scores, **initial_report, "final_labels": sorted(final_labels)},
        **usage,
    }


def score(case: dict[str, Any]) -> dict[str, Any]:
    """Chạy case trong KB tạm, không seed hệ thống hay gọi dịch vụ ngoài."""
    scenario = case["input"]["trigger"]
    user = case["identity"]
    identity = Identity(**user, channel="web", channel_user_id=user["user_id"])
    request = ContentPlanRequest.model_validate(scenario["request"])
    fixtures = yaml.safe_load((ROOT / "data/marketing/labeled_bad_posts.yaml").read_text(encoding="utf-8"))
    labeled = {fixture["id"]: fixture for fixture in fixtures}
    with TemporaryDirectory(prefix="uc10-eval-") as tmp:
        retriever = _retriever()
        knowledge = _load_knowledge(identity, request, retriever)
        if not isinstance(knowledge, _Knowledge):
            raise RuntimeError(knowledge)
        tracer = Tracer(
            root=case.get("_trace_dir") or Path(tmp) / "traces",
            user_id=identity.user_id,
            role=identity.role,
            department=identity.department,
            period=request.month,
            cloud=False,
        )
        if scenario.get("benchmark"):
            with tracer.timed("node", "score_labeled_posts", agent="marketing") as span:
                raw = _benchmark(labeled, knowledge, case["expected"])
                span.set_output(raw["scores"])
        else:
            raw = _monthly(scenario, case["expected"], request, identity, retriever, knowledge, tracer, labeled)
        if case.get("_trace_dir"):
            raw["trace_path"] = str(tracer.path)
        return raw
