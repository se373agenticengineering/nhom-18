"""Trả lời câu hỏi quy định có trích dẫn (node `sop_qa` của UC-02)."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from opsagent.rag.access import Requester
from opsagent.rag.citations import find_citations, validate_answer
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.schemas import Citation, KbAnswer, KbHit
from opsagent.rag.tool import hit_to_dict, wrap_untrusted

log = logging.getLogger("opsagent.rag.answer")

SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "answer.md").read_text(encoding="utf-8")
ABSTAIN_TOKEN = "KHONG_TIM_THAY"
MAX_RETRIES = 2
TOP_K = 5

DEPARTMENT_NAMES = {
    "hr": "Nhân sự",
    "finance": "Kế toán",
    "ops": "Vận hành",
    "sales": "Kinh doanh",
    "marketing": "Tiếp thị",
    "cs": "Chăm sóc khách hàng",
}


class ChatLLM(Protocol):
    """Phần cần dùng của `BaseLLMClient` trong core/llm.py (#104)."""

    def generate(self, messages: list[dict[str, Any]], temperature: float = 0.0, **kwargs: Any) -> Any: ...


def build_context(hits: list[KbHit]) -> str:
    blocks = []
    for h in hits:
        c = h.chunk
        header = f"{c.citation()} {' > '.join(c.heading_path)} | version={c.version} status={c.status}"
        blocks.append(f"{header}\n{wrap_untrusted(c.text)}")
    return "\n\n".join(blocks)


def abstain_answer(hits: list[KbHit]) -> KbAnswer:
    dept = hits[0].chunk.department if hits else None
    text = "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."
    if dept:
        text += f" Bạn có thể hỏi phòng {DEPARTMENT_NAMES[dept]}."
    return KbAnswer(answer=text, citations=[], abstained=True, suggested_department=dept)


def answer_question(
    identity: Requester,
    question: str,
    retriever: HybridRetriever,
    llm: ChatLLM,
    tau: float | None = None,
    tracer: Any = None,
) -> tuple[KbAnswer, list[KbHit]]:
    """Truy xuất, sinh câu trả lời, kiểm trích dẫn; sai thì cho LLM sửa tối đa 2 lần, vẫn sai thì từ chối.

    `tau` là ngưỡng điểm reranker để coi là "đủ căn cứ"; None khi không có reranker thật
    (lúc đó chỉ dựa vào việc LLM trả KHONG_TIM_THAY). `tracer` là `core.trace.Tracer`, có thì
    ghi span cho từng node.
    """
    with _span(tracer, "node", "hybrid_retrieve", {"query": question, "k": TOP_K}) as span:
        hits = retriever.search(identity, question, k=TOP_K)
        span.set_output(
            [{"chunk_id": h.chunk.chunk_id, "score": round(h.score, 4), "sources": h.sources} for h in hits]
        )
    if not hits or (tau is not None and hits[0].score < tau):
        return _finish(tracer, abstain_answer(hits)), hits

    context = [h.chunk for h in hits]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Documents:\n{build_context(hits)}\n\nQuestion: {question}"},
    ]
    for attempt in range(MAX_RETRIES + 1):
        with _span(tracer, "llm", "generate_answer", {"attempt": attempt + 1}) as span:
            text = (llm.generate(messages=messages, temperature=0.0).content or "").strip()
            span.set_output(text)
        if text == ABSTAIN_TOKEN or not text.replace(ABSTAIN_TOKEN, "").strip():
            return _finish(tracer, abstain_answer(hits)), hits
        text = text.replace(ABSTAIN_TOKEN, "").strip()
        with _span(tracer, "node", "validate_citations", {"attempt": attempt + 1}) as span:
            errors = validate_answer(text, context)
            span.set_output(errors)
        if not errors:
            return _finish(tracer, _to_answer(text, hits)), hits
        log.info("sop_qa: câu trả lời lần %d chưa đạt: %s", attempt + 1, errors)
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": "Your answer failed the citation check:\n- "
                + "\n- ".join(errors)
                + f"\nRewrite it following the rules, or reply {ABSTAIN_TOKEN}.",
            },
        ]
    return _finish(tracer, abstain_answer(hits)), hits


class _NoSpan:
    def set_output(self, output: Any) -> None:
        pass


@contextmanager
def _span(tracer: Any, kind: str, name: str, input: Any):
    if tracer is None:
        yield _NoSpan()
    else:
        with tracer.timed(kind, name, agent="sop_qa", input=input) as span:
            yield span


def _finish(tracer: Any, answer: KbAnswer) -> KbAnswer:
    if tracer is not None:
        tracer.span(kind="node", name="final_answer", agent="sop_qa", output=answer.model_dump())
    return answer


def _to_answer(text: str, hits: list[KbHit]) -> KbAnswer:
    by_ref = {(h.chunk.doc_id, h.chunk.section): h.chunk for h in hits}
    citations, used_superseded = [], False
    for doc_id, section in dict.fromkeys(find_citations(text)):
        chunk = by_ref.get((doc_id, section)) or next(c for (d, s), c in by_ref.items() if d == doc_id)
        citations.append(Citation(doc_id=doc_id, section=section, quote=chunk.text[:160]))
        used_superseded |= chunk.status == "superseded"
    return KbAnswer(
        answer=text,
        citations=citations,
        abstained=False,
        suggested_department=hits[0].chunk.department,
        used_superseded=used_superseded,
    )


def sop_qa(
    identity: Requester,
    question: str,
    retriever: HybridRetriever,
    llm: ChatLLM,
    tau: float | None = None,
    tracer: Any = None,
):
    """Đầu ra cho UC-01 khi `route = "sop"`: `{"hits": [...], "answer": KbAnswer}` (spec UC-02 §4)."""
    answer, hits = answer_question(identity, question, retriever, llm, tau, tracer)
    return {"hits": [hit_to_dict(h) for h in hits], "answer": answer.model_dump()}
