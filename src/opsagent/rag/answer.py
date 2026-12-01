"""Trả lời câu hỏi quy định có trích dẫn (node `sop_qa` của UC-02)."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from opsagent.rag.access import Requester
from opsagent.rag.bm25 import strip_accents
from opsagent.rag.citations import find_citations, resolve, validate_answer
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.schemas import Citation, KbAnswer, KbHit
from opsagent.rag.tool import hit_to_dict, wrap_untrusted

log = logging.getLogger("opsagent.rag.answer")

SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "answer.md").read_text(encoding="utf-8")
ABSTAIN_TOKEN = "KHONG_TIM_THAY"
MAX_RETRIES = 2
TOP_K = 5
# Ngưỡng điểm cross-encoder (sigmoid 0–1) để coi là đủ căn cứ. Chỉ dùng khi bật reranker thật;
# không rerank thì điểm chỉ là thứ hạng nên bỏ ngưỡng, việc từ chối dựa vào LLM trả KHONG_TIM_THAY.
DEFAULT_TAU = 0.3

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


# Gợi ý phòng ban khi từ chối, theo từ khoá trong câu hỏi (đã bỏ dấu).
DEPARTMENT_KEYWORDS = {
    "hr": ("luong", "phep", "nghi", "cham cong", "tuyen dung", "bao hiem", "ca lam", "phuc loi"),
    "finance": ("hoa don", "thanh toan", "tam ung", "cong tac phi", "chung tu", "but toan", "chi tien"),
    "ops": ("ton kho", "pha che", "quan", "kho", "nguyen lieu", "may", "ve sinh", "su co"),
    "sales": ("khuyen mai", "diem", "thanh vien", "doanh nghiep", "chiet khau", "bao gia"),
    "cs": ("khieu nai", "doi mon", "hoan tien", "khach hang"),
    "marketing": ("logo", "fanpage", "thuong hieu", "quang cao"),
}


def build_context(hits: list[KbHit]) -> str:
    """Header (trích dẫn, version, status) do code sinh nằm ngoài; mọi thứ lấy từ tài liệu, kể cả tiêu đề, nằm trong
    <untrusted_data>."""
    blocks = []
    for h in hits:
        c = h.chunk
        header = f"{c.citation()} | version={c.version} status={c.status}"
        blocks.append(f"{header}\n{wrap_untrusted(' > '.join(c.heading_path) + chr(10) + c.text)}")
    return "\n\n".join(blocks)


def suggest_department(question: str, hits: list[KbHit]) -> str | None:
    """Theo từ khoá của câu hỏi trước; không khớp thì lấy phòng ban xuất hiện nhiều nhất trong các hit."""
    words = set(strip_accents(question).split())
    plain = " ".join(strip_accents(question).split())
    for dept, keys in DEPARTMENT_KEYWORDS.items():
        if any((k in plain) if " " in k else (k in words) for k in keys):
            return dept
    if not hits:
        return None
    depts = [h.chunk.department for h in hits]
    return max(dict.fromkeys(depts), key=depts.count)


def abstain_answer(hits: list[KbHit], question: str = "") -> KbAnswer:
    dept = suggest_department(question, hits)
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

    `tau` là ngưỡng điểm reranker để coi là "đủ căn cứ". Không truyền thì dùng `DEFAULT_TAU` khi retriever có
    reranker thật, và bỏ ngưỡng khi không rerank. `tracer` là `core.trace.Tracer`, có thì ghi span cho từng node.
    """
    if tau is None and getattr(getattr(retriever, "reranker", None), "name", "none") != "none":
        tau = DEFAULT_TAU
    with _span(tracer, "node", "hybrid_retrieve", {"query": question, "k": TOP_K}) as span:
        hits = retriever.search(identity, question, k=TOP_K)
        span.set_output(
            [{"chunk_id": h.chunk.chunk_id, "score": round(h.score, 4), "sources": h.sources} for h in hits]
        )
    if not hits or (tau is not None and hits[0].score < tau):
        return _finish(tracer, abstain_answer(hits, question)), hits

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
            return _finish(tracer, abstain_answer(hits, question)), hits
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
    return _finish(tracer, abstain_answer(hits, question)), hits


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
    context = [h.chunk for h in hits]
    citations, used_superseded = [], False
    for ref in dict.fromkeys(find_citations(text)):
        chunks = resolve(ref, context)  # cùng cách map với validator, nên đã qua validator thì luôn có chunk
        citations.append(Citation(doc_id=ref[0], section=ref[1], quote=chunks[0].text[:160]))
        used_superseded |= any(c.status == "superseded" for c in chunks)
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
