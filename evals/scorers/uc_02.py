"""Scorer UC-02 (hỏi đáp quy định có trích dẫn): chạy `answer_question` thật rồi so với `expected` của case.

Truy xuất dùng cấu hình mặc định của UC-02 (hybrid RRF, không rerank; xem docs/uc/UC-02-eval.md) trên kho
`data/kb/`. Phần sinh câu trả lời gọi LLM theo `.env` (`LLM_API_KEY` qua core/llm.py, hoặc `OPENAI_*`); không có LLM
thì case chỉ khai metric truy xuất (`recall_at_*`) vẫn chấm được, case khai metric cần câu trả lời thì thành lỗi.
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
RETRIEVAL_METRICS = ("recall_at_5", "recall_at_3")
DEFAULT_METRICS = ["citation_existence", "abstention", "no_forbidden_docs", "recall_at_5"]


class LlmNotConfigured(RuntimeError):
    pass


class UsageMeter:
    """Bọc LLM để cộng token và chi phí của một case (runner ghi vào summary).

    Adapter không biết giá (usage.cost_usd là None) thì chi phí của case là None (chưa biết), không ghi 0.
    """

    def __init__(self, llm: Any):
        self.llm = llm
        self.tokens_in = self.tokens_out = 0
        self.cost_usd: float | None = 0.0

    def generate(self, messages, temperature: float = 0.0, **kwargs):
        response = self.llm.generate(messages=messages, temperature=temperature, **kwargs)
        usage = getattr(response, "usage", None)
        if usage is not None:
            self.tokens_in += getattr(usage, "tokens_in", 0) or 0
            self.tokens_out += getattr(usage, "tokens_out", 0) or 0
            cost = getattr(usage, "cost_usd", None)
            self.cost_usd = None if cost is None or self.cost_usd is None else self.cost_usd + cost
        return response


@lru_cache(maxsize=1)
def default_retriever() -> HybridRetriever:
    name = os.getenv("UC02_EVAL_EMBEDDER") or DEFAULT_MODEL
    store = KbStore(STORE_ROOT / name.replace("/", "_"), get_embedder(name))
    ingest(KB_DIR, store)  # upsert theo doc_id nên chạy lại không sinh chunk trùng
    return HybridRetriever(store, NoRerank())


_llm: Any = None


def default_llm() -> Any | None:
    """LLM theo `.env`; None khi chưa cấu hình key. Lỗi khác (import hỏng, cấu hình sai) được ném ra nguyên vẹn
    để người chạy thấy đúng nguyên nhân, và không cache kết quả lỗi để lần sau thử lại được."""
    global _llm
    if _llm is None:
        from evals.uc02_compare import load_llm

        try:
            _llm = load_llm()
        except KeyError as exc:  # thiếu OPENAI_API_KEY / OPENAI_MODEL
            raise LlmNotConfigured(f"thiếu biến môi trường {exc}") from exc
    return _llm


def retrieval_scores(case: dict[str, Any], hits) -> dict[str, float]:
    ranked = [h.chunk.chunk_id for h in hits]
    gold = case["expected"].get("gold_chunks", [])
    if not gold:
        return {}
    return {
        "recall_at_5": sum(g in ranked[:5] for g in gold) / len(gold),
        "recall_at_3": sum(g in ranked[:3] for g in gold) / len(gold),
    }


def _metric_ok(name: str, value: Any) -> bool:
    # recall phải bằng 1.0: mọi chunk đáp án (kể cả câu ghép nhiều tài liệu) đều nằm trong top-k
    return value == 1.0 if name in RETRIEVAL_METRICS else bool(value)


def evaluate(case: dict[str, Any], answer, hits) -> tuple[bool, dict[str, Any]]:
    """Chấm theo các metric case khai trong `metrics` (không khai thì dùng `DEFAULT_METRICS`).

    `no_forbidden_docs` luôn bắt buộc. `answer_match` và `mentions_superseded` chỉ tính khi `expected` có
    `answer_contains` / `must_mention_superseded`, vì đó là đáp án mẫu case tự đặt ra.
    """
    expected = case["expected"]
    scores: dict[str, Any] = retrieval_scores(case, hits)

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
    if expected.get("answer_contains") and not expected.get("abstain"):
        scores["answer_match"] = not answer.abstained and all(s.lower() in text for s in expected["answer_contains"])
    if expected.get("must_mention_superseded"):
        scores["mentions_superseded"] = "hết hiệu lực" in text

    declared = case.get("metrics") or DEFAULT_METRICS
    required = [m for m in declared if m in scores]
    # Không lộ tài liệu cấm luôn bắt buộc, case có khai hay không; đáp án mẫu bắt buộc khi case đặt ra.
    extra = ("no_forbidden_docs", "answer_match", "mentions_superseded")
    required += [m for m in extra if m in scores and m not in required]
    return all(_metric_ok(m, scores[m]) for m in required), scores


def score(case: dict[str, Any], retriever: HybridRetriever | None = None, llm: Any = None) -> dict[str, Any]:
    retriever = retriever or default_retriever()
    who = SimpleNamespace(**case["identity"])
    question = case["input"]["message"]
    declared = case.get("metrics") or DEFAULT_METRICS
    if llm is None:
        try:
            llm = default_llm()
        except LlmNotConfigured as exc:
            if NEEDS_ANSWER & set(declared) or not set(declared) <= set(RETRIEVAL_METRICS):
                raise RuntimeError(
                    f"cần LLM để chấm câu trả lời ({exc}): đặt LLM_API_KEY hoặc OPENAI_API_KEY trong .env"
                ) from exc
            # Case chỉ khai metric truy xuất: chấm được mà không cần câu trả lời.
            scores = retrieval_scores(case, retriever.search(who, question, k=5))
            passed = all(_metric_ok(m, scores.get(m)) for m in declared)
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
        "cost_usd": None if meter.cost_usd is None else round(meter.cost_usd, 6),
    }
