"""Trả lời câu hỏi quy định có trích dẫn (node `sop_qa` của UC-02)."""

from __future__ import annotations

import logging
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
) -> tuple[KbAnswer, list[KbHit]]:
    """Truy xuất, sinh câu trả lời, kiểm trích dẫn; sai thì cho LLM sửa tối đa 2 lần, vẫn sai thì từ chối.

    `tau` là ngưỡng điểm reranker để coi là "đủ căn cứ"; None khi không có reranker thật
    (lúc đó chỉ dựa vào việc LLM trả KHONG_TIM_THAY).
    """
    hits = retriever.search(identity, question, k=TOP_K)
    if not hits or (tau is not None and hits[0].score < tau):
        return abstain_answer(hits), hits

    context = [h.chunk for h in hits]
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Documents:\n{build_context(hits)}\n\nQuestion: {question}"},
    ]
    for attempt in range(MAX_RETRIES + 1):
        text = (llm.generate(messages=messages, temperature=0.0).content or "").strip()
        if text == ABSTAIN_TOKEN or not text.replace(ABSTAIN_TOKEN, "").strip():
            return abstain_answer(hits), hits
        text = text.replace(ABSTAIN_TOKEN, "").strip()
        errors = validate_answer(text, context)
        if not errors:
            return _to_answer(text, hits), hits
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
    return abstain_answer(hits), hits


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


def sop_qa(identity: Requester, question: str, retriever: HybridRetriever, llm: ChatLLM, tau: float | None = None):
    """Đầu ra cho UC-01 khi `route = "sop"`: `{"hits": [...], "answer": KbAnswer}` (spec UC-02 §4)."""
    answer, hits = answer_question(identity, question, retriever, llm, tau)
    return {"hits": [hit_to_dict(h) for h in hits], "answer": answer.model_dump()}
