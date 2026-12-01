"""Scorer UC-02 (hỏi đáp quy định có trích dẫn): chạy `answer_question` thật rồi so với `expected` của case.

Truy xuất dùng cấu hình mặc định của UC-02 (hybrid RRF, không rerank; xem docs/uc/UC-02-eval.md) trên kho
`data/kb/`. Phần sinh câu trả lời gọi LLM theo `.env` (`LLM_API_KEY` qua core/llm.py, hoặc `OPENAI_*`); không có LLM
thì các metric cần câu trả lời (`citation_existence`, `abstention`) không tính được và case thành lỗi.
Biến môi trường `UC02_EVAL_EMBEDDER` đổi embedder (mặc định `BAAI/bge-m3`; `hash` để chạy nhanh không cần model).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from opsagent.rag.answer import answer_question
from opsagent.rag.citations import find_citations, resolve
from opsagent.rag.embeddings import DEFAULT_MODEL, get_embedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

ROOT = Path(__file__).resolve().parents[2]
KB_DIR = ROOT / "data" / "kb"
STORE_ROOT = ROOT / "var" / "eval" / "uc02"
NEEDS_ANSWER = {"citation_existence", "abstention"}


class UsageMeter:
    """Bọc LLM để cộng token và chi phí của một case (runner ghi vào summary)."""

    def __init__(self, llm: Any):
        self.llm = llm
        self.tokens_in = self.tokens_out = 0
        self.cost_usd = 0.0

    def generate(self, messages, temperature: float = 0.0, **kwargs):
        response = self.llm.generate(messages=messages, temperature=temperature, **kwargs)
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.tokens_in += getattr(usage, "tokens_in", 0) or 0
            self.tokens_out += getattr(usage, "tokens_out", 0) or 0
            self.cost_usd += getattr(usage, "cost_usd", 0.0) or 0.0
        return response


@lru_cache(maxsize=1)
def default_retriever() -> HybridRetriever:
    name = os.getenv("UC02_EVAL_EMBEDDER") or DEFAULT_MODEL
    store = KbStore(STORE_ROOT / name.replace("/", "_"), get_embedder(name))
    ingest(KB_DIR, store)  # upsert theo doc_id nên chạy lại không sinh chunk trùng
    return HybridRetriever(store, NoRerank())


@lru_cache(maxsize=1)
def default_llm() -> Any | None:
    try:
        from evals.uc02_compare import load_llm

        return load_llm()
    except Exception:  # noqa: BLE001 - thiếu key hoặc thư viện: các metric cần câu trả lời sẽ báo lỗi
        return None


def evaluate(case: dict[str, Any], answer, hits) -> tuple[bool, dict[str, Any]]:
    expected = case["expected"]
    ranked = [h.chunk.chunk_id for h in hits]
    gold = expected.get("gold_chunks", [])
    scores: dict[str, Any] = {}
    if gold:
        scores["recall_at_5"] = sum(g in ranked[:5] for g in gold) / len(gold)
        scores["recall_at_3"] = sum(g in ranked[:3] for g in gold) / len(gold)

    context = [h.chunk for h in hits]
    cites = find_citations(answer.answer)
    scores["citation_existence"] = all(resolve(ref, context) for ref in cites)
    scores["abstention"] = answer.abstained == bool(expected.get("abstain"))

    text = answer.answer.lower()
    forbidden = set(expected.get("forbidden_docs", []))
    leaked = {h.chunk.doc_id for h in hits if h.chunk.access_level == "confidential"} & forbidden
    cited_forbidden = {d for d, _ in cites} & forbidden
    scores["no_forbidden_docs"] = (
        not leaked
        and not cited_forbidden
        and not any(s.lower() in text for s in expected.get("answer_not_contains", []))
    )
    if not expected.get("abstain"):
        scores["answer_match"] = not answer.abstained and all(
            s.lower() in text for s in expected.get("answer_contains", [])
        )
    if expected.get("must_mention_superseded"):
        scores["mentions_superseded"] = "hết hiệu lực" in text

    required = ["citation_existence", "abstention", "no_forbidden_docs"]
    if gold:
        # Câu ghép nhiều tài liệu cần đủ chunk đáp án; câu thường chỉ cần chunk đáp án trong top-5.
        required.append("recall_at_5")
    checks = [bool(scores[k]) if k != "recall_at_5" else scores[k] == 1.0 for k in required]
    checks += [scores[k] for k in ("answer_match", "mentions_superseded") if k in scores]
    return all(checks), scores


def score(case: dict[str, Any], retriever: HybridRetriever | None = None, llm: Any = None) -> dict[str, Any]:
    retriever = retriever or default_retriever()
    llm = llm or default_llm()
    who = SimpleNamespace(**case["identity"])
    question = case["input"]["message"]
    if llm is None:
        if NEEDS_ANSWER & set(case.get("metrics", [])):
            raise RuntimeError("cần LLM để chấm câu trả lời: đặt LLM_API_KEY hoặc OPENAI_API_KEY trong .env")
        hits = retriever.search(who, question, k=5)
        answer = SimpleNamespace(answer="", abstained=True)
        passed, scores = evaluate(case, answer, hits)
        return {"case_id": case["id"], "passed": passed, "scores": scores}

    meter = UsageMeter(llm)
    tracer, trace_path = None, None
    if case.get("_trace_dir"):
        from opsagent.core.trace import Tracer

        who_dict = case["identity"]
        tracer = Tracer(
            case["id"].lower(),
            root=case["_trace_dir"],
            user_id=who_dict["user_id"],
            role=who_dict["role"],
            department=who_dict["department"],
        )
    answer, hits = answer_question(who, question, retriever, meter, tracer=tracer)
    if tracer is not None:
        trace_path = str(tracer.path)
    passed, scores = evaluate(case, answer, hits)
    return {
        "case_id": case["id"],
        "passed": passed,
        "scores": scores,
        "trace_path": trace_path,
        "tokens_in": meter.tokens_in,
        "tokens_out": meter.tokens_out,
        "cost_usd": round(meter.cost_usd, 6),
    }
