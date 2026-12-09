"""So sánh cấu hình RAG của UC-02 trên golden set (issue #33).

Chạy: python -m evals.uc02_compare [--configs A,B,C,D] [--no-llm] [--out docs/uc/UC-02-eval.md]

A  baseline vector: embed chỉ thân đoạn, chỉ dense, không ưu tiên bản hiệu lực
B  heading + metadata: embed kèm mã văn bản và heading_path, chỉ dense, ưu tiên bản hiệu lực
C  hybrid: B + BM25, gộp RRF
D  cascade: C + rerank bge-reranker-v2-m3

Cần `python -m opsagent.rag.ingest` trước (store `var/chroma`). Phần sinh câu trả lời gọi LLM theo
`core/llm.py` khi `.env` có `LLM_API_KEY` (hoặc `LLM_PROVIDER` là fake/local),
không thì theo OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import yaml

from opsagent.rag.access import access_where, can_read
from opsagent.rag.answer import answer_question
from opsagent.rag.citations import find_citations
from opsagent.rag.embeddings import DEFAULT_MODEL, get_embedder
from opsagent.rag.ingest import DEFAULT_STORE_DIR, ingest
from opsagent.rag.rerank import NoRerank, get_reranker
from opsagent.rag.retriever import HybridRetriever, asks_history
from opsagent.rag.schemas import KbChunk, KbHit
from opsagent.rag.store import KbStore

ROOT = Path(__file__).resolve().parents[1]
CASES_DIR = ROOT / "evals" / "cases" / "UC-02"
KB_DIR = ROOT / "data" / "kb"
DEFAULT_OUT = ROOT / "docs" / "uc" / "UC-02-eval.md"


class PlainTextStore(KbStore):
    """Store của cấu hình A: embed chỉ thân đoạn, không có tiêu đề hay mã văn bản."""

    def upsert_document(self, doc_id: str, chunks: list[KbChunk]) -> None:
        embeddings = self.embedder.embed([c.text for c in chunks]) if chunks else []
        self.delete_document(doc_id)
        if chunks:
            self._col.add(
                ids=[c.chunk_id for c in chunks],
                documents=[c.text for c in chunks],
                metadatas=[c.to_metadata() for c in chunks],
                embeddings=embeddings,
            )


class DenseRetriever:
    """Chỉ dùng vector, cùng bộ lọc quyền với HybridRetriever. `prefer_active=False` cho cấu hình A."""

    def __init__(self, store: KbStore, prefer_active: bool):
        self.store = store
        self.prefer_active = prefer_active

    def search(self, identity, query: str, k: int = 5) -> list[KbHit]:
        chunks = self.store.query(query, k, where=access_where(identity))
        hits = [
            KbHit(chunk=c, score=1.0 - i / max(len(chunks), 1), sources=["dense"])
            for i, c in enumerate(chunks)
            if can_read(identity, c.access_level, c.department)
        ]
        if self.prefer_active:
            hits.sort(key=lambda h: (h.chunk.status == "active" or asks_history(query, h.chunk), h.score), reverse=True)
        return hits


def build_retrievers(names: list[str], store_root: Path) -> dict:
    embedder = get_embedder(os.getenv("EMBEDDING_MODEL") or DEFAULT_MODEL)
    store = KbStore(store_root, embedder)
    out = {}
    if "A" in names:
        plain = PlainTextStore(store_root, embedder, collection="kb_chunks_plain")
        if plain.count() == 0:
            ingest(KB_DIR, plain)
        out["A"] = DenseRetriever(plain, prefer_active=False)
    if "B" in names:
        out["B"] = DenseRetriever(store, prefer_active=True)
    if "C" in names:
        out["C"] = HybridRetriever(store, NoRerank())
    if "D" in names:
        out["D"] = HybridRetriever(store, get_reranker("BAAI/bge-reranker-v2-m3"))
    return out


def load_llm():
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if os.getenv("LLM_API_KEY") or os.getenv("LLM_PROVIDER") in ("fake", "local"):
        from opsagent.core.llm import get_llm

        return get_llm()
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"], base_url=os.getenv("OPENAI_BASE_URL") or None)
    model = os.environ["OPENAI_MODEL"]

    class _LLM:
        def generate(self, messages, temperature=0.0, **kwargs):
            r = client.chat.completions.create(model=model, messages=messages, temperature=temperature)
            usage = SimpleNamespace(
                tokens_in=getattr(r.usage, "prompt_tokens", 0) or 0,
                tokens_out=getattr(r.usage, "completion_tokens", 0) or 0,
                cost_usd=None,  # adapter không có bảng giá theo model: để trống thay vì báo 0
            )
            return SimpleNamespace(content=r.choices[0].message.content, usage=usage)

    return _LLM()


def load_cases() -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(CASES_DIR.glob("*.yaml"))]


def retrieval_scores(ranked: list[str], gold: list[str]) -> dict[str, float]:
    """Recall@k = tỉ lệ chunk đáp án nằm trong top-k; MRR theo chunk đáp án đầu tiên."""
    first = next((i for i, cid in enumerate(ranked, 1) if cid in gold), None)
    return {
        "recall@5": sum(g in ranked[:5] for g in gold) / len(gold),
        "recall@20": sum(g in ranked[:20] for g in gold) / len(gold),
        "precision@5": sum(cid in gold for cid in ranked[:5]) / 5,
        "mrr": 1 / first if first else 0.0,
    }


def run_config(name: str, retriever, cases: list[dict], llm) -> dict:
    rows, latencies = [], []
    for case in cases:
        who = SimpleNamespace(**case["identity"])
        exp = case["expected"]
        query = case["input"]["message"]
        t = time.perf_counter()
        hits = retriever.search(who, query, k=20)
        latencies.append(time.perf_counter() - t)
        ranked = [h.chunk.chunk_id for h in hits]
        row = {"id": case["id"], "retrieval": exp["retrieval"], "top5": ranked[:5]}
        if exp.get("gold_chunks"):
            row.update(retrieval_scores(ranked, exp["gold_chunks"]))

        if llm is not None:
            answer, ctx = answer_question(who, query, retriever, llm)
            refs = {(h.chunk.doc_id, h.chunk.section) for h in ctx}
            cites = find_citations(answer.answer)
            row["abstained"] = answer.abstained
            row["should_abstain"] = bool(exp.get("abstain"))
            row["citations_ok"] = all(
                r in refs or any(r[0] == d and r[1] == s.split(".")[0] for d, s in refs) for r in cites
            )
            text = answer.answer.lower()
            row["content_ok"] = (
                not answer.abstained
                and all(s.lower() in text for s in exp.get("answer_contains", []))
                and not any(s.lower() in text for s in exp.get("answer_not_contains", []))
            )
            row["answer"] = answer.answer
        rows.append(row)
    return {"rows": rows, "latency_p50_s": statistics.median(latencies)}


def summarize(result: dict) -> dict[str, float | None]:
    rows = result["rows"]
    gold = [r for r in rows if "recall@5" in r]
    s = {m: statistics.mean(r[m] for r in gold) for m in ("recall@5", "recall@20", "precision@5", "mrr")}
    s["latency_p50_s"] = result["latency_p50_s"]
    gen = [r for r in rows if "abstained" in r]
    if gen:
        answerable = [r for r in gen if not r["should_abstain"]]
        must_abstain = [r for r in gen if r["should_abstain"]]
        answered = [r for r in gen if not r["abstained"]]
        s["answer_match"] = statistics.mean(r["content_ok"] for r in answerable)
        s["citation_existence"] = statistics.mean(r["citations_ok"] for r in answered) if answered else None
        s["abstention"] = statistics.mean(r["abstained"] for r in must_abstain)
        s["false_abstain"] = statistics.mean(r["abstained"] for r in answerable)
    return s


def to_markdown(summaries: dict[str, dict], n_cases: int, with_llm: bool) -> str:
    cols = [
        ("recall@5", "Recall@5"),
        ("recall@20", "Recall@20"),
        ("precision@5", "Precision@5"),
        ("mrr", "MRR"),
    ]
    if with_llm:
        cols += [
            ("answer_match", "Đúng đáp án mẫu"),
            ("abstention", "Abstention"),
            ("false_abstain", "Từ chối nhầm"),
        ]
    cols.append(("latency_p50_s", "Latency p50 (s)"))
    head = "| Cấu hình | " + " | ".join(c[1] for c in cols) + " |"
    sep = "|---|" + "---|" * len(cols)
    lines = [head, sep]
    for name, s in summaries.items():
        vals = []
        for col, _ in cols:
            v = s.get(col)
            vals.append("—" if v is None else (f"{v:.2f}" if col == "latency_p50_s" else f"{v:.3f}"))
        lines.append(f"| {name} | " + " | ".join(vals) + " |")
    return f"Golden set: {n_cases} câu (`evals/cases/UC-02/`).\n\n" + "\n".join(lines) + "\n"


TRACE_SAMPLES = ("UC02-002", "UC02-005", "UC02-009", "UC02-015", "UC02-022", "UC02-026")


def write_trace_samples(retriever, llm, cases: list[dict]) -> None:
    """Ghi trace mẫu (contracts §7) cho vài case tiêu biểu vào traces/samples/UC-02/."""
    from opsagent.core.trace import Tracer

    root = ROOT / "traces" / "samples" / "UC-02"
    for case in (c for c in cases if c["id"] in TRACE_SAMPLES):
        who = case["identity"]
        run_id = case["id"].lower()
        target = root / f"{run_id}.jsonl"
        target.unlink(missing_ok=True)
        tracer = Tracer(run_id, root=root, user_id=who["user_id"], role=who["role"], department=who["department"])
        answer_question(SimpleNamespace(**who), case["input"]["message"], retriever, llm, tracer=tracer)
        # Tracer ghi theo thư mục ngày; trace mẫu để phẳng trong UC-02/ như các UC khác.
        tracer.path.replace(target)
        if not any(tracer.path.parent.iterdir()):
            tracer.path.parent.rmdir()
        print(f"trace: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--configs", default="A,B,C,D")
    parser.add_argument("--no-llm", action="store_true", help="chỉ đo truy xuất")
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE_DIR)
    parser.add_argument("--out", type=Path, default=None, help="ghi bảng markdown ra file này")
    parser.add_argument("--trace-samples", metavar="CONFIG", help="chỉ ghi trace mẫu bằng cấu hình này rồi thoát")
    args = parser.parse_args()

    cases = load_cases()
    if args.trace_samples:
        write_trace_samples(build_retrievers([args.trace_samples], args.store)[args.trace_samples], load_llm(), cases)
        return

    names = [n.strip() for n in args.configs.split(",")]
    llm = None if args.no_llm else load_llm()
    retrievers = build_retrievers(names, args.store)
    results = {n: run_config(n, retrievers[n], cases, llm) for n in names}
    summaries = {n: summarize(r) for n, r in results.items()}

    table = to_markdown(summaries, len(cases), llm is not None)
    print(table)
    out_dir = ROOT / "evals" / "results" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "uc02_compare.json").write_text(
        json.dumps({"summaries": summaries, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"chi tiết: {out_dir / 'uc02_compare.json'}")
    if args.out:
        args.out.write_text(table, encoding="utf-8")


if __name__ == "__main__":
    main()
