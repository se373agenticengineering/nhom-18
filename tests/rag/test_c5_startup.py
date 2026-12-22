"""C5: đường BM25 dự phòng bỏ quy chế hết hiệu lực; retriever mặc định chỉ khởi tạo một lần khi nhiều luồng gọi."""

import threading
from pathlib import Path

from opsagent.assistant.sop import _bm25_sop_search
from opsagent.core.schemas import Identity
from opsagent.rag import tool

KB = Path(__file__).resolve().parents[2] / "data" / "kb"
STAFF = Identity(
    user_id="emp_012", role="staff", department="ops", branch="q1", channel="web", channel_user_id="emp_012"
)


def test_bm25_fallback_skips_superseded_documents():
    hits = _bm25_sop_search(KB, STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", k=5)
    assert hits and all("hr-02" not in h["citation"] for h in hits)


def test_bm25_fallback_keeps_old_policy_when_user_asks_about_2025():
    hits = _bm25_sop_search(KB, STAFF, "Quy chế nghỉ phép năm 2025 quy định bao nhiêu ngày phép?", k=5)
    assert any("hr-02" in h["citation"] for h in hits)


def test_default_retriever_builds_once_under_concurrency(monkeypatch):
    calls = []

    def fake_build():
        calls.append(1)
        return object()

    tool._build_retriever.cache_clear()
    monkeypatch.setattr(tool, "get_kb_store", lambda *a, **k: fake_build())
    monkeypatch.setattr(tool, "get_embedder", lambda: None)
    monkeypatch.setattr(tool, "get_reranker", lambda: None)
    monkeypatch.setattr(tool, "HybridRetriever", lambda store, reranker: store)
    out = []
    threads = [threading.Thread(target=lambda: out.append(tool.default_retriever())) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    tool._build_retriever.cache_clear()
    assert len(calls) == 1 and len({id(o) for o in out}) == 1
