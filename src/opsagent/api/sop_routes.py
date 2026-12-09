"""API hỏi đáp SOP / quy định nội bộ có trích dẫn cho màn hình Web `/sop` (UC-02, fix_be.md §2.1)."""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from opsagent.core.schemas import Identity
from opsagent.policy import hooks
from opsagent.policy.messages import denial_message
from opsagent.rag.access import can_read
from opsagent.rag.answer import DEPARTMENT_NAMES, answer_question, suggest_department
from opsagent.rag.bm25 import Bm25
from opsagent.rag.chunker import chunk_document
from opsagent.rag.loader import load_kb
from opsagent.rag.schemas import KbHit
from opsagent.rag.tool import hit_to_dict

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]

_FALLBACK_HTML = (
    "<!doctype html><html lang='vi'><head><meta charset='utf-8'><title>Hỏi đáp SOP</title></head>"
    "<body><h1>Hỏi đáp SOP &amp; Quy định nội bộ (UC-02)</h1>"
    "<p>Giao diện tĩnh đang chờ bổ sung tại web/sop.html; API POST /api/sop/ask đã sẵn sàng.</p>"
    "</body></html>"
)


class SopQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)


def _hit_view(h: KbHit) -> dict[str, Any]:
    return {
        **hit_to_dict(h),
        "doc_id": h.chunk.doc_id,
        "section": h.chunk.section,
        "version": h.chunk.version,
        "status": h.chunk.status,
        "access_level": h.chunk.access_level,
        "department": h.chunk.department,
        "title": h.chunk.heading_path[0] if h.chunk.heading_path else "",
    }


def _enrich_citations(
    citations: list[dict[str, Any]],
    hits: list[KbHit],
    doc_titles: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    by_exact = {(h.chunk.doc_id, h.chunk.section): h.chunk for h in hits}
    by_doc = {h.chunk.doc_id: h.chunk for h in hits}
    enriched: list[dict[str, Any]] = []
    for c in citations:
        doc_id = c.get("doc_id", "")
        section = c.get("section", "")
        chunk = by_exact.get((doc_id, section)) or by_doc.get(doc_id)
        quote = c.get("quote") or c.get("excerpt") or (chunk.text[:220] if chunk else "")
        title = (doc_titles or {}).get(doc_id) or (chunk.heading_path[0] if chunk and chunk.heading_path else "")
        enriched.append(
            {
                "doc_id": doc_id,
                "section": section,
                "title": title,
                "version": chunk.version if chunk else "",
                "status": chunk.status if chunk else "active",
                "access_level": chunk.access_level if chunk else "internal",
                "department": chunk.department if chunk else "",
                "quote": quote,
                "excerpt": quote,
            }
        )
    return enriched


def _offline_bm25_answer(kb_dir: Path, identity: Identity, question: str, k: int = 5) -> dict[str, Any]:
    """Fallback BM25 có lọc `can_read` khi chưa cấu hình LLM hoặc vector store."""
    docs = load_kb(kb_dir)
    doc_titles = {d.doc_id: d.title for d in docs}
    chunks = [c for d in docs for c in chunk_document(d)]
    allowed = [c for c in chunks if can_read(identity, c.access_level, c.department)]
    if not allowed:
        dept = suggest_department(question, [])
        msg = "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."
        if dept:
            msg += f" Bạn có thể hỏi phòng {DEPARTMENT_NAMES[dept]}."
        return {
            "answer": msg,
            "citations": [],
            "abstained": True,
            "suggested_department": dept,
            "used_superseded": False,
            "hits": [],
        }
    bm25 = Bm25([f"{c.doc_id} {c.section} {c.embed_text()}" for c in allowed])
    ranked = sorted(zip(bm25.scores(question), allowed, strict=True), key=lambda p: p[0], reverse=True)
    hits = [KbHit(chunk=chunk, score=float(score), sources=["bm25"]) for score, chunk in ranked if score > 0][:k]
    if not hits:
        dept = suggest_department(question, [])
        msg = "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."
        if dept:
            msg += f" Bạn có thể hỏi phòng {DEPARTMENT_NAMES[dept]}."
        return {
            "answer": msg,
            "citations": [],
            "abstained": True,
            "suggested_department": dept,
            "used_superseded": False,
            "hits": [],
        }
    top = hits[0].chunk
    raw_cites = [{"doc_id": h.chunk.doc_id, "section": h.chunk.section, "quote": h.chunk.text[:220]} for h in hits[:2]]
    cites = _enrich_citations(raw_cites, hits, doc_titles=doc_titles)
    note = " (tài liệu này đã hết hiệu lực)" if top.status == "superseded" else ""
    return {
        "answer": f"Theo {top.citation()}{note}: {top.text[:400]}",
        "citations": cites,
        "abstained": False,
        "suggested_department": top.department,
        "used_superseded": any(h.chunk.status == "superseded" for h in hits[:2]),
        "hits": [_hit_view(h) for h in hits],
    }


_UNSET = object()


class _Bm25FallbackRetriever:
    """Retriever BM25 cục bộ có lọc `can_read`, dùng làm đầu vào cho LLM khi Chroma chưa sẵn sàng."""

    def __init__(self, kb_dir: Path) -> None:
        docs = load_kb(kb_dir)
        self._chunks = [c for d in docs for c in chunk_document(d)]

    def search(self, identity: Identity, query: str, k: int = 5) -> list[KbHit]:
        allowed = [c for c in self._chunks if can_read(identity, c.access_level, c.department)]
        if not allowed:
            return []
        bm25 = Bm25([f"{c.doc_id} {c.section} {c.embed_text()}" for c in allowed])
        ranked = sorted(zip(bm25.scores(query), allowed, strict=True), key=lambda p: p[0], reverse=True)
        return [KbHit(chunk=chunk, score=float(score), sources=["bm25"]) for score, chunk in ranked if score > 0][:k]


def sop_router(
    session_dep: Callable[..., dict[str, Any]],
    *,
    kb_dir: Path | str | None = None,
    retriever: Any = _UNSET,
    llm: Any = _UNSET,
    web_dir: Path | str | None = None,
) -> APIRouter:
    router = APIRouter()
    resolved_kb = Path(kb_dir or ROOT / "data" / "kb")
    resolved_web = Path(web_dir or ROOT / "web")
    state: dict[str, Any] = {
        "retriever": None if retriever is _UNSET else retriever,
        "llm": None if llm is _UNSET else llm,
        "llm_explicit": llm is not _UNSET,
        "retriever_loaded": retriever is not _UNSET,
    }

    def _get_retriever() -> Any:
        if state["retriever_loaded"]:
            return state["retriever"]
        state["retriever_loaded"] = True
        try:
            from opsagent.rag.ingest import DEFAULT_STORE_DIR
            from opsagent.rag.tool import default_retriever

            if not Path(DEFAULT_STORE_DIR).is_dir():
                return None
            cand = default_retriever()
            if not hasattr(cand, "store") or cand.store.doc_ids():
                state["retriever"] = cand
        except Exception as exc:  # noqa: BLE001
            log.info("SOP API chuyển sang BM25 vì HybridRetriever chưa sẵn sàng (%s)", exc)
            state["retriever"] = None
        return state["retriever"]

    def _get_llm() -> Any:
        if state["llm_explicit"]:
            return state["llm"]
        if state["llm"] is not None:
            return state["llm"]
        if os.getenv("LLM_API_KEY") or os.getenv("LLM_PROVIDER") in {"local", "fake"}:
            try:
                from opsagent.core.llm import get_llm

                state["llm"] = get_llm()
            except Exception as exc:  # noqa: BLE001
                log.info("SOP API không nạp được LLM (%s)", exc)
        return state["llm"]

    def _doc_titles() -> dict[str, str]:
        if "doc_titles" not in state:
            try:
                state["doc_titles"] = {d.doc_id: d.title for d in load_kb(resolved_kb)} if resolved_kb.is_dir() else {}
            except Exception:  # noqa: BLE001
                state["doc_titles"] = {}
        return state["doc_titles"]

    @router.get("/sop", response_class=HTMLResponse)
    def sop_page() -> str:
        page = resolved_web / "sop.html"
        return page.read_text(encoding="utf-8") if page.is_file() else _FALLBACK_HTML

    @router.post("/api/sop/ask")
    def sop_ask(
        payload: SopQuestion,
        request: Request,
    ) -> dict[str, Any]:
        current = session_dep(request)
        ident = Identity(**current["identity"])
        run_id = f"run_sop_{uuid.uuid4().hex[:10]}"
        verdict = hooks.check_resource(ident, "kb.document", "read", run_id=run_id, tool="api:sop_ask")
        if not verdict.allowed:
            raise HTTPException(403, denial_message(verdict.reason, "kb.document"))

        active_retriever = _get_retriever()
        active_llm = _get_llm()
        if active_llm is not None:
            eff_retriever = active_retriever if active_retriever is not None else _Bm25FallbackRetriever(resolved_kb)
            ans_obj, raw_hits = answer_question(ident, payload.question, eff_retriever, active_llm)
            ans = ans_obj.model_dump()
            return {
                "run_id": run_id,
                "answer": ans["answer"],
                "citations": _enrich_citations(ans.get("citations") or [], raw_hits, doc_titles=_doc_titles()),
                "abstained": bool(ans.get("abstained")),
                "suggested_department": ans.get("suggested_department"),
                "used_superseded": bool(ans.get("used_superseded")),
                "hits": [_hit_view(h) for h in raw_hits],
            }
        if active_retriever is not None:
            hits = active_retriever.search(ident, payload.question, k=5)
            if not hits:
                dept = suggest_department(payload.question, [])
                msg = "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."
                if dept:
                    msg += f" Bạn có thể hỏi phòng {DEPARTMENT_NAMES[dept]}."
                return {
                    "run_id": run_id,
                    "answer": msg,
                    "citations": [],
                    "abstained": True,
                    "suggested_department": dept,
                    "used_superseded": False,
                    "hits": [],
                }
            top = hits[0].chunk
            raw_cites = [
                {"doc_id": h.chunk.doc_id, "section": h.chunk.section, "quote": h.chunk.text[:220]} for h in hits[:2]
            ]
            return {
                "run_id": run_id,
                "answer": f"Theo {top.citation()}: {top.text[:400]}",
                "citations": _enrich_citations(raw_cites, hits, doc_titles=_doc_titles()),
                "abstained": False,
                "suggested_department": top.department,
                "used_superseded": any(h.chunk.status == "superseded" for h in hits[:2]),
                "hits": [_hit_view(h) for h in hits],
            }
        fallback = _offline_bm25_answer(resolved_kb, ident, payload.question)
        return {"run_id": run_id, **fallback}

    return router
