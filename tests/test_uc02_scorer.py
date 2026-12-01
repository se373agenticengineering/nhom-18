from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from evals.run import run_case
from evals.scorers import uc_02
from opsagent.rag.embeddings import HashEmbedder
from opsagent.rag.ingest import ingest
from opsagent.rag.rerank import NoRerank
from opsagent.rag.retriever import HybridRetriever
from opsagent.rag.store import KbStore

CASES = Path(__file__).resolve().parents[1] / "evals" / "cases" / "UC-02"


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply

    def generate(self, messages, temperature=0.0, **kwargs):
        usage = SimpleNamespace(tokens_in=100, tokens_out=20, cost_usd=0.0001)
        return SimpleNamespace(content=self.reply, usage=usage)


@pytest.fixture(scope="module")
def retriever(tmp_path_factory):
    store = KbStore(tmp_path_factory.mktemp("chroma"), HashEmbedder())
    ingest(uc_02.KB_DIR, store)
    return HybridRetriever(store, NoRerank())


def case(case_id):
    return yaml.safe_load((CASES / f"{case_id}.yaml").read_text(encoding="utf-8"))


def test_grounded_answer_passes_with_all_declared_metrics(retriever):
    c = case("UC02-001")
    reply = "Mỗi nhân viên chính thức có 14 ngày phép năm hưởng nguyên lương [hr-03-quy-che-nghi-phep-2026 §1.1]."
    result = run_case(c, lambda x: uc_02.score(x, retriever, FakeLLM(reply)))
    assert result["status"] == "ok" and result["passed"], result
    assert result["tokens_in"] == 100 and result["cost_usd"] > 0


def test_fabricated_answer_is_refused_by_validator_so_case_fails(retriever):
    reply = "Mỗi nhân viên chính thức có 30 ngày phép năm hưởng nguyên lương [hr-03-quy-che-nghi-phep-2026 §1.1]."
    raw = uc_02.score(case("UC02-001"), retriever, FakeLLM(reply))
    assert not raw["passed"] and not raw["scores"]["answer_match"]


def test_out_of_kb_question_must_abstain(retriever):
    c = case("UC02-020")
    assert uc_02.score(c, retriever, FakeLLM("KHONG_TIM_THAY"))["passed"]
    answered = SimpleNamespace(answer="Quán cho mang thú cưng.", abstained=False)
    passed, scores = uc_02.evaluate(c, answered, [])
    assert not passed and not scores["abstention"]


def test_citing_forbidden_document_fails(retriever):
    c = case("UC02-001")
    hits = retriever.search(SimpleNamespace(**c["identity"]), c["input"]["message"], k=5)
    old = SimpleNamespace(
        answer="Mỗi nhân viên chính thức có 12 ngày phép năm [hr-02-quy-che-nghi-phep-2025 §1.1].", abstained=False
    )
    passed, scores = uc_02.evaluate(c, old, hits)
    assert not passed and not scores["no_forbidden_docs"]


def test_trace_written_to_run_dir(retriever, tmp_path):
    c = {**case("UC02-020"), "_trace_dir": str(tmp_path)}
    raw = uc_02.score(c, retriever, FakeLLM("KHONG_TIM_THAY"))
    assert raw["trace_path"] and Path(raw["trace_path"]).exists()


def test_missing_llm_is_an_error_not_a_pass(retriever, monkeypatch):
    monkeypatch.setattr(uc_02, "default_llm", lambda: None)
    result = run_case(case("UC02-001"), lambda x: uc_02.score(x, retriever))
    assert result["status"] == "error" and "cần LLM" in result["error"]
