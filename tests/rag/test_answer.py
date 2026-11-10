from pathlib import Path
from types import SimpleNamespace

import pytest

from opsagent.rag.answer import ABSTAIN_TOKEN, answer_question, build_context, sop_qa
from opsagent.rag.citations import validate_answer
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

KB_DIR = Path(__file__).resolve().parents[2] / "data" / "kb"
STAFF = SimpleNamespace(department="ops", role="staff")
LEAVE = "hr-03-quy-che-nghi-phep-2026"


class FakeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def generate(self, messages, temperature=0.0, **kwargs):
        self.calls.append(messages)
        return SimpleNamespace(content=self.replies.pop(0))


@pytest.fixture(scope="module")
def retriever(tmp_path_factory):
    store = KbStore(tmp_path_factory.mktemp("chroma"), HashEmbedder())
    ingest(KB_DIR, store)
    return HybridRetriever(store, NoRerank())


@pytest.fixture(scope="module")
def leave_chunk(retriever):
    return next(c for c in retriever.store.all_chunks() if c.chunk_id == f"{LEAVE}#1.1")


GOOD = f"Nhân viên chính thức có 14 ngày phép năm hưởng nguyên lương [{LEAVE} §1.1]."


def test_validate_accepts_grounded_answer(leave_chunk):
    assert validate_answer(GOOD, [leave_chunk]) == []


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ("Nhân viên chính thức có 14 ngày phép năm hưởng nguyên lương.", "thiếu trích dẫn"),
        (f"Nhân viên chính thức có 14 ngày phép năm [{LEAVE} §9.9].", "không có trong tài liệu"),
        (f"Nhân viên chính thức có 20 ngày phép năm hưởng nguyên lương [{LEAVE} §1.1].", "số ['20']"),
        (f"Quán mở cửa lúc bảy giờ sáng mỗi ngày trong tuần [{LEAVE} §1.1].", "không khớp nội dung"),
    ],
)
def test_validate_rejects(leave_chunk, answer, error):
    assert any(error in e for e in validate_answer(answer, [leave_chunk]))


def test_answer_passes_first_time(retriever):
    llm = FakeLLM(GOOD)
    answer, hits = answer_question(STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", retriever, llm)
    assert not answer.abstained
    assert [(c.doc_id, c.section) for c in answer.citations] == [(LEAVE, "1.1")]
    assert not answer.used_superseded
    assert len(llm.calls) == 1


def test_bad_citation_is_retried_then_fixed(retriever):
    llm = FakeLLM(f"Có 14 ngày phép năm hưởng nguyên lương [{LEAVE} §9.9].", GOOD)
    answer, _ = answer_question(STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", retriever, llm)
    assert not answer.abstained and len(llm.calls) == 2
    assert "citation check" in llm.calls[1][-1]["content"]


def test_abstain_after_max_retries(retriever):
    bad = "Nhân viên chính thức có 30 ngày phép năm hưởng nguyên lương."
    llm = FakeLLM(bad, bad, bad)
    answer, _ = answer_question(STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", retriever, llm)
    assert answer.abstained and len(llm.calls) == 3
    assert answer.suggested_department


def test_llm_abstain_token(retriever):
    answer, _ = answer_question(STAFF, "Quán có cho mang thú cưng không?", retriever, FakeLLM(ABSTAIN_TOKEN))
    assert answer.abstained and answer.citations == []
    assert "Không tìm thấy" in answer.answer


def test_low_score_abstains_without_llm(retriever):
    llm = FakeLLM()
    answer, _ = answer_question(STAFF, "Quán có cho mang thú cưng không?", retriever, llm, tau=2.0)
    assert answer.abstained and llm.calls == []


def test_context_wraps_untrusted_and_marks_status(retriever):
    hits = retriever.search(STAFF, "Hướng dẫn vệ sinh lưỡi máy xay cà phê", k=5)
    ctx = build_context(hits)
    assert ctx.count("<untrusted_data>") == len(hits)
    assert "status=active" in ctx


def test_superseded_citation_flagged(retriever):
    old = "hr-02-quy-che-nghi-phep-2025"
    reply = f"Năm 2025 phép chưa dùng được chuyển sang năm sau tối đa 5 ngày, đã hết hiệu lực [{old} §3.1]."
    answer, _ = answer_question(STAFF, "Năm 2025 phép tồn được chuyển tối đa mấy ngày?", retriever, FakeLLM(reply))
    assert answer.used_superseded


def test_sop_qa_output_shape(retriever):
    out = sop_qa(STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", retriever, FakeLLM(GOOD))
    assert set(out) == {"hits", "answer"}
    assert out["answer"]["citations"][0]["doc_id"] == LEAVE


def test_partial_answer_with_not_found_sentence(leave_chunk):
    answer = GOOD + " Tài liệu không đề cập tới chế độ nghỉ thai sản."
    assert validate_answer(answer, [leave_chunk]) == []


def test_trace_spans(retriever, tmp_path):
    from opsagent.core.trace import Tracer, read_trace

    tracer = Tracer("uc02-test", root=tmp_path, user_id="emp_012", role="staff", department="ops")
    answer_question(STAFF, "Nhân viên chính thức có bao nhiêu ngày phép năm?", retriever, FakeLLM(GOOD), tracer=tracer)
    names = [s["name"] for s in read_trace("uc02-test", root=tmp_path)]
    assert names == ["hybrid_retrieve", "generate_answer", "validate_citations", "final_answer"]
