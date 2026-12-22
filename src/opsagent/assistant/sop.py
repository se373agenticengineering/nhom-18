"""Nhánh `sop` của router (UC-02): trả lời quy định bằng RAG, dự phòng BM25 cục bộ."""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opsagent.core.llm import BaseLLMClient
from opsagent.core.prompts import load_prompt
from opsagent.core.schemas import Identity
from opsagent.graph.classify import _sanitize_context_text
from opsagent.rag.access import can_read
from opsagent.rag.bm25 import Bm25, strip_accents
from opsagent.rag.chunker import chunk_document
from opsagent.rag.citations import validate_answer
from opsagent.rag.loader import load_kb
from opsagent.rag.retriever import asks_history

log = logging.getLogger(__name__)

# (tóm tắt, các lượt gần nhất) của run đang chạy; `DemoOpsAgent.run` đặt trước khi gọi graph.
ACTIVE_CONVERSATION_CONTEXT: contextvars.ContextVar[tuple[str, list[dict[str, str]]]] = contextvars.ContextVar(
    "opsagent_active_conversation_context",
    default=("", []),
)


def _bm25_sop_search(kb_dir: Path, identity: Identity, query: str, k: int = 3) -> list[dict[str, Any]]:
    """Tra cứu KB bằng BM25 thuần Python có lọc quyền `can_read` (dùng khi chưa có Chroma/embedder)."""
    docs = load_kb(kb_dir)
    chunks = [chunk for doc in docs for chunk in chunk_document(doc)]
    # Bản đã bị thay thế chỉ dùng khi người hỏi nhắc tới quy định cũ (giống đường vector).
    allowed = [
        c
        for c in chunks
        if can_read(identity, c.access_level, c.department) and (c.status == "active" or asks_history(query, c))
    ]
    if not allowed:
        return []
    bm25 = Bm25([f"{c.doc_id} {c.section} {c.embed_text()}" for c in allowed])
    ranked = sorted(zip(bm25.scores(query), allowed, strict=True), key=lambda pair: pair[0], reverse=True)
    hits = [chunk for score, chunk in ranked if score > 0][:k]
    if not hits:
        return []
    return [{"citation": h.citation(), "version": h.version, "text": h.text[:350], "chunk": h} for h in hits]


def _extractive_answer(snippets_list: list[dict[str, Any]]) -> str:
    """Trả nguyên văn đoạn quy định liên quan nhất kèm nguồn, không để model diễn giải."""
    top = snippets_list[0]
    return f"Theo quy định hiện hành {top['citation']}:\n{top['text'].strip()}"


def _contextualize_sop_query(message: str, history: list[dict[str, str]]) -> str:
    """Bổ sung chủ đề câu SOP trước nếu người dùng hỏi nối tiếp cho một câu SOP trước đó trong cùng phiên chat."""
    if not history:
        return message
    sop_prev = [t for t in history if t.get("route") == "sop" and t.get("user")]
    if not sop_prev:
        return message
    plain = strip_accents(message).strip().strip("\"'“”")
    words = plain.split()
    standalone_starts = (
        "quy trinh ",
        "quy dinh ",
        "chinh sach ",
        "huong dan ",
        "nhan vien ",
        "doi ca ",
        "nghi phep ",
        "gio mo cua",
    )
    followup_starts = ("con ", "vay ")
    followup_refs = (
        "noi ro",
        "chi tiet",
        "tiep theo",
        "y tren",
        "do thi sao",
        "thi sao",
        "truong hop do",
        "muc do",
        "dieu do",
        "quy dinh do",
    )
    starts_with_followup = plain.startswith(followup_starts) or (
        plain.startswith("the ") and not plain.startswith("the nao")
    )
    has_followup_ref = any(f" {ref}" in f" {plain}" for ref in followup_refs)
    has_followup_cue = starts_with_followup or has_followup_ref
    if plain.startswith(standalone_starts) and not has_followup_cue:
        return message
    is_followup = len(words) <= 12 and has_followup_cue
    if not is_followup:
        return message
    anchor = sop_prev[-1].get("user", "").strip()
    if not anchor or anchor == message.strip():
        return message
    return f"{anchor} — {message}"


def make_sop_handler(
    llm: BaseLLMClient | None,
    kb_dir: Path,
    retriever: Any = None,
) -> Callable[[str, Identity], str]:
    def sop(message: str, identity: Identity) -> str:
        _, history = ACTIVE_CONVERSATION_CONTEXT.get()
        effective_query = _contextualize_sop_query(message, history)
        active_retriever = retriever
        if active_retriever is None:
            try:
                from opsagent.rag.tool import default_retriever

                candidate = default_retriever()
                if not hasattr(candidate, "store") or candidate.store.doc_ids():
                    active_retriever = candidate
            except Exception as exc:  # noqa: BLE001
                log.info("Dùng BM25 cục bộ cho UC-02 vì retriever vector chưa sẵn sàng (%s)", exc)

        if active_retriever is not None and llm is not None and getattr(llm, "provider", "") not in {"fake", "demo"}:
            try:
                from opsagent.rag.answer import sop_qa

                out = sop_qa(identity, effective_query, active_retriever, llm)
                ans = (out.get("answer") or {}).get("answer")
                if isinstance(ans, str) and ans.strip():
                    return ans.strip()
            except ImportError:
                pass

        snippets_list: list[dict[str, Any]] = []
        if active_retriever is not None:
            try:
                hits = active_retriever.search(identity, effective_query, k=3)
                snippets_list = [
                    {
                        "citation": h.chunk.citation(),
                        "version": h.chunk.version,
                        "text": h.chunk.text[:400],
                        "chunk": h.chunk,
                    }
                    for h in hits
                ]
            except Exception as exc:  # noqa: BLE001
                log.info("Dùng BM25 cục bộ cho UC-02 vì retriever lỗi (%s)", exc)
                snippets_list = _bm25_sop_search(kb_dir, identity, effective_query, k=3)
        else:
            snippets_list = _bm25_sop_search(kb_dir, identity, effective_query, k=3)

        if not snippets_list:
            return "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."

        if llm is not None and getattr(llm, "provider", "") not in {"fake", "demo"}:
            snippets = _sanitize_context_text(
                "\n".join(f"{s['citation']} ({s['version']}): {s['text']}" for s in snippets_list)
            )
            prior_block = ""
            if history and effective_query != message:
                prior_topic = _sanitize_context_text(history[-1].get("user", ""))
                if prior_topic:
                    prior_block = (
                        "\n<conversation_context>\n"
                        "<untrusted_data>\n"
                        f"Prior topic: {prior_topic}\n"
                        "</untrusted_data>\n"
                        "</conversation_context>"
                    )
            prompt = [
                {
                    "role": "system",
                    "content": load_prompt("orchestrator", "sop.md"),
                },
                {
                    "role": "user",
                    "content": (
                        f"Passages:\n<untrusted_data>\n{snippets}\n</untrusted_data>{prior_block}\nQ: {message}"
                    ),
                },
            ]
            reply = (llm.generate(prompt, temperature=0.0).content or "").strip()
            if reply:
                chunks = [s["chunk"] for s in snippets_list if s.get("chunk") is not None]
                errors = validate_answer(reply, chunks) if chunks else []
                if not errors:
                    return reply
                # Câu trả lời không bám đoạn trích (sai số, thiếu nguồn, trộn bản cũ): trả nguyên văn đoạn trích.
                log.info("Câu trả lời UC-02 dự phòng không qua kiểm tra nguồn: %s", errors[:3])
                return _extractive_answer(snippets_list)

        return "Mình chưa tổng hợp được câu trả lời từ tài liệu lúc này. Bạn thử hỏi lại sau ít phút nhé."

    return sop
