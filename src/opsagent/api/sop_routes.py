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
from opsagent.core.trace import Tracer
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


def _search_only_response(
    hits: list[KbHit],
    question: str,
    *,
    retriever_mode: str,
) -> dict[str, Any]:
    """Trả đoạn truy xuất ở chế độ chỉ tìm kiếm khi chưa có LLM; không đóng khung chunk thô thành câu trả lời."""
    dept = suggest_department(question, hits)
    if not hits:
        msg = "Không tìm thấy quy định phù hợp trong tài liệu bạn được phép xem."
        if dept:
            msg += f" Bạn có thể hỏi phòng {DEPARTMENT_NAMES[dept]}."
        return {
            "answer": msg,
            "citations": [],
            "abstained": True,
            "mode": "search_only",
            "retriever_mode": retriever_mode,
            "suggested_department": dept,
            "used_superseded": False,
            "hits": [],
        }
    msg = (
        "Chế độ tìm kiếm (chưa có câu trả lời tổng hợp vì chưa cấu hình LLM). "
        "Dưới đây là các đoạn trích tài liệu bạn được phép xem có thể liên quan; "
        "nội dung thô chưa qua kiểm chứng trích dẫn."
    )
    if dept:
        msg += f" Bạn có thể hỏi thêm phòng {DEPARTMENT_NAMES[dept]}."
    return {
        "answer": msg,
        "citations": [],
        "abstained": True,
        "mode": "search_only",
        "retriever_mode": retriever_mode,
        "suggested_department": dept,
        "used_superseded": False,
        "hits": [_hit_view(h) for h in hits],
    }


def _offline_bm25_answer(kb_dir: Path, identity: Identity, question: str, k: int = 5) -> dict[str, Any]:
    """Chế độ tìm kiếm dự phòng BM25 (có lọc `can_read`) khi chưa có LLM hoặc vector store."""
    retriever = _Bm25FallbackRetriever(kb_dir)
    hits = retriever.search(identity, question, k=k)
    return _search_only_response(hits, question, retriever_mode="bm25_fallback")


_UNSET = object()


class _Bm25FallbackRetriever:
    """Chế độ truy xuất dự phòng chỉ dùng BM25 thuần (có lọc `can_read`) khi Chroma/HybridRetriever chưa sẵn sàng.

    Lưu ý: không xếp bản `active` trước `superseded` và không có `identifier_ranking` (#162), nên chất lượng
    truy xuất thấp hơn `HybridRetriever` chuẩn của UC-02.
    """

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
    trace_root: Path | str | None = None,
) -> APIRouter:
    router = APIRouter()
    resolved_kb = Path(kb_dir or ROOT / "data" / "kb")
    resolved_web = Path(web_dir or ROOT / "web")
    resolved_trace_root = Path(trace_root) if trace_root is not None else None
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

            cloud_vector = os.getenv("OPSAGENT_USE_CLOUD_DB") == "1" and bool(
                os.getenv("QDRANT_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip()
            )
            if not cloud_vector and not Path(DEFAULT_STORE_DIR).is_dir():
                return None
            cand = default_retriever()
            if not hasattr(cand, "store") or cand.store.doc_ids():
                state["retriever"] = cand
        except Exception as exc:  # noqa: BLE001
            log.info("SOP API chuyển sang chế độ dự phòng BM25 vì HybridRetriever chưa sẵn sàng (%s)", exc)
            state["retriever"] = None
        return state["retriever"]

    def _get_llm() -> Any:
        if state["llm_explicit"]:
            return state["llm"]
        if state["llm"] is not None:
            return state["llm"]
        try:
            from dotenv import load_dotenv

            load_dotenv(ROOT / ".env")
        except ImportError:
            pass
        try:
            from opsagent.core.llm import get_llm

            if os.getenv("LLM_API_KEY") or os.getenv("LLM_PROVIDER") in {"local", "fake"}:
                state["llm"] = get_llm()
            elif os.getenv("OPENAI_API_KEY"):
                state["llm"] = get_llm(
                    provider="openai",
                    model=os.getenv("OPENAI_MODEL") or None,
                    api_key=os.getenv("OPENAI_API_KEY"),
                    base_url=os.getenv("OPENAI_BASE_URL") or None,
                )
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

        tracer = Tracer(
            run_id,
            root=resolved_trace_root,
            user_id=ident.user_id,
            role=ident.role,
            department=ident.department,
        )
        active_retriever = _get_retriever()
        active_llm = _get_llm()
        if active_llm is not None:
            retriever_mode = "hybrid" if active_retriever is not None else "bm25_fallback"
            eff_retriever = active_retriever if active_retriever is not None else _Bm25FallbackRetriever(resolved_kb)
            ans_obj, raw_hits = answer_question(ident, payload.question, eff_retriever, active_llm, tracer=tracer)
            ans = ans_obj.model_dump()
            return {
                "run_id": run_id,
                "mode": "grounded_llm",
                "retriever_mode": retriever_mode,
                "answer": ans["answer"],
                "citations": _enrich_citations(ans.get("citations") or [], raw_hits, doc_titles=_doc_titles()),
                "abstained": bool(ans.get("abstained")),
                "suggested_department": ans.get("suggested_department"),
                "used_superseded": bool(ans.get("used_superseded")),
                "hits": [_hit_view(h) for h in raw_hits],
            }

        if active_retriever is not None:
            hits = active_retriever.search(ident, payload.question, k=5)
            out = _search_only_response(hits, payload.question, retriever_mode="hybrid")
        else:
            out = _offline_bm25_answer(resolved_kb, ident, payload.question)
        tracer.span(
            kind="node",
            name="sop_search_only",
            agent="sop_qa",
            input={"question": payload.question, "retriever_mode": out["retriever_mode"]},
            output={"hit_count": len(out["hits"]), "abstained": True, "mode": "search_only"},
        )
        return {"run_id": run_id, **out}

    return router
