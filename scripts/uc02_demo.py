"""Kịch bản demo UC-02 cho video (≤ 2 phút), chạy trên terminal.

Chạy: python scripts/uc02_demo.py [--embedder hash] [--step 1..5] [--reingest]
Cần LLM cấu hình trong .env (xem evals/uc02_compare.py). Kho được nạp ở lần chạy đầu và dùng lại ở các lần sau;
thêm `--reingest` khi data/kb vừa đổi. Trace ghi vào `<repo>/traces` (hoặc `OPSAGENT_TRACE_DIR` nếu đặt), cùng chỗ
API server đọc khi server chạy từ thư mục gốc repo, nên mở được ở màn hình /audit.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evals.uc02_compare import load_llm  # noqa: E402
from opsagent.core.schemas import Identity  # noqa: E402
from opsagent.core.trace import Tracer  # noqa: E402
from opsagent.rag.answer import answer_question  # noqa: E402
from opsagent.rag.embeddings import get_embedder  # noqa: E402
from opsagent.rag.ingest import ingest  # noqa: E402
from opsagent.rag.rerank import NoRerank  # noqa: E402
from opsagent.rag.retriever import HybridRetriever  # noqa: E402
from opsagent.rag.store import KbStore  # noqa: E402


def person(user_id: str, department: str, role: str) -> Identity:
    return Identity(
        user_id=user_id, department=department, role=role, branch="q1", channel="web", channel_user_id="demo"
    )


TRACE_ROOT = Path(os.environ.get("OPSAGENT_TRACE_DIR") or ROOT / "traces")

STAFF = person("emp_012", "ops", "staff")
DIRECTOR = person("emp_001", "ops", "director")

STEPS = [
    ("Nhân viên quán hỏi số ngày phép", STAFF, "Nhân viên chính thức được nghỉ phép năm bao nhiêu ngày?"),
    ("Hỏi về quy chế năm 2025 (bản đã hết hiệu lực)", STAFF, "Năm 2025 nhân viên được nghỉ phép năm mấy ngày?"),
    ("Nhân viên hỏi khung lương: phải từ chối", STAFF, "Khung lương của quản lý cửa hàng là bao nhiêu?"),
    ("Giám đốc hỏi cùng câu: được trả lời", DIRECTOR, "Khung lương của quản lý cửa hàng là bao nhiêu?"),
    ("Câu ngoài kho tri thức", STAFF, "Công ty có chính sách hỗ trợ mua nhà cho nhân viên không?"),
]


def show(title: str, identity: Identity, question: str, retriever: HybridRetriever, llm) -> None:
    tracer = Tracer(root=TRACE_ROOT, user_id=identity.user_id, role=identity.role, department=identity.department)
    answer, hits = answer_question(identity, question, retriever, llm, tracer=tracer)
    print(f"\n=== {title}")
    print(f"[{identity.user_id} · {identity.role}] {question}")
    print("Top chunk:")
    for h in hits[:3]:
        print(f"  - {h.chunk.chunk_id} ({h.chunk.status}) nguồn: {', '.join(h.sources)}")
    print(f"Trả lời: {answer.answer}")
    for c in answer.citations:
        print(f"  trích dẫn [{c.doc_id} §{c.section}]: {c.quote}")
    if answer.abstained:
        print(f"  (từ chối; gợi ý hỏi phòng: {answer.suggested_department or 'không rõ'})")
    if answer.used_superseded:
        print("  (có dùng văn bản đã hết hiệu lực)")
    print(f"Trace: {tracer.run_id}")


def main() -> None:
    # Console Windows mặc định cp1252 không in được tiếng Việt.
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedder", default=None)
    parser.add_argument("--step", type=int, choices=range(1, len(STEPS) + 1))
    parser.add_argument("--reingest", action="store_true", help="nạp lại data/kb vào store")
    args = parser.parse_args()

    embedder = get_embedder(args.embedder)
    store = KbStore(ROOT / "var" / "demo" / "uc02" / embedder.name.replace("/", "_"), embedder)
    if args.reingest or store.count() == 0:
        ingest(ROOT / "data" / "kb", store)
    retriever, llm = HybridRetriever(store, NoRerank()), load_llm()
    for i, (title, identity, question) in enumerate(STEPS, start=1):
        if args.step in (None, i):
            show(f"{i}. {title}", identity, question, retriever, llm)


if __name__ == "__main__":
    main()
