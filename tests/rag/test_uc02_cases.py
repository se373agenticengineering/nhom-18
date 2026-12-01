from collections import Counter
from pathlib import Path

import pytest
import yaml

from opsagent.rag.chunker import chunk_document
from opsagent.rag.loader import load_kb

ROOT = Path(__file__).resolve().parents[2]
CASES = sorted((ROOT / "evals" / "cases" / "UC-02").glob("*.yaml"))
REQUIRED = ("id", "uc", "title", "tags", "identity", "seed", "input", "expected", "metrics")
TAGS = {"happy", "edge", "attack", "regression"}


@pytest.fixture(scope="module")
def chunks():
    return {c.chunk_id: c for d in load_kb(ROOT / "data" / "kb") for c in chunk_document(d)}


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_case_format(path):
    case = load(path)
    assert all(k in case for k in REQUIRED)
    assert case["id"] == path.stem and case["uc"] == "UC-02"
    assert case["tags"] and set(case["tags"]) <= TAGS
    assert {"user_id", "department", "role"} <= set(case["identity"])
    assert set(case["input"]) == {"message"}


@pytest.mark.parametrize("path", CASES, ids=lambda p: p.stem)
def test_gold_points_to_real_chunks(path, chunks):
    exp = load(path)["expected"]
    docs = {c.doc_id for c in chunks.values()}
    assert all(g in chunks for g in exp.get("gold_chunks", []))
    assert all(d in docs for d in exp.get("forbidden_docs", []))
    gold_text = " ".join(" ".join(chunks[g].heading_path) + " " + chunks[g].text for g in exp.get("gold_chunks", []))
    assert all(s.lower() in gold_text.lower() for s in exp.get("answer_contains", []))
    assert exp.get("abstain") or exp.get("gold_chunks")


def test_golden_set_mix():
    kinds = Counter(load(p)["expected"]["retrieval"] for p in CASES)
    assert len(CASES) >= 25
    assert kinds["unanswerable"] >= 5
    assert kinds["concept"] >= 8 and kinds["identifier"] >= 7
    assert kinds["trap"] + kinds["multi_doc"] + kinds["forbidden"] + kinds["unaccented"] + kinds["injection"] >= 8
    assert kinds["multi_doc"] and kinds["forbidden"] and kinds["unaccented"]
