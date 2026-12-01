from __future__ import annotations

import os
from typing import Protocol

DEFAULT_RERANKER = "BAAI/bge-reranker-v2-m3"


class Reranker(Protocol):
    name: str

    def score(self, query: str, texts: list[str]) -> list[float]: ...


class CrossEncoderReranker:
    def __init__(self, model: str = DEFAULT_RERANKER, max_length: int = 384):
        from sentence_transformers import CrossEncoder

        self.name = model
        self._model = CrossEncoder(model, max_length=max_length)

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        return [float(s) for s in self._model.predict([(query, t) for t in texts])]


class NoRerank:
    """Giữ nguyên thứ tự RRF; dùng cho test, CI và cấu hình so sánh không rerank."""

    name = "none"

    def score(self, query: str, texts: list[str]) -> list[float]:
        return [1.0 - i / (len(texts) or 1) for i in range(len(texts))]


def get_reranker(name: str | None = None) -> Reranker:
    # Pipeline mặc định không rerank (cấu hình C, docs/uc/UC-02-eval.md); DEFAULT_RERANKER chỉ dùng khi bật rerank.
    name = name or os.getenv("RERANKER_MODEL") or "none"
    return NoRerank() if name == "none" else CrossEncoderReranker(name)
