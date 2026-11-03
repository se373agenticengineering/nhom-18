from __future__ import annotations

import hashlib
import math
import os
import re
import unicodedata
from typing import Protocol

DEFAULT_MODEL = "BAAI/bge-m3"


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class SentenceTransformerEmbedder:
    def __init__(self, model: str = DEFAULT_MODEL):
        from sentence_transformers import SentenceTransformer

        self.name = model
        self._model = SentenceTransformer(model)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._model.encode(texts, normalize_embeddings=True).tolist()


class HashEmbedder:
    """Embedding giả lập không cần tải model, dùng cho test và CI.

    Mỗi từ (đã bỏ dấu, viết thường) được băm vào một trong `dim` ô; vector là
    số lần xuất hiện, chuẩn hoá độ dài 1. Hai câu dùng chung nhiều từ sẽ gần
    nhau. Không hiểu nghĩa nên chỉ dùng để kiểm luồng, không dùng để đánh giá.
    """

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.name = f"hash-{dim}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        plain = unicodedata.normalize("NFD", text.lower()).encode("ascii", "ignore").decode()
        vec = [0.0] * self.dim
        for word in re.findall(r"\w+", plain):
            vec[int(hashlib.md5(word.encode(), usedforsecurity=False).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


def get_embedder(name: str | None = None) -> Embedder:
    name = name or os.getenv("EMBEDDING_MODEL") or DEFAULT_MODEL
    if name.startswith("hash"):
        dim = name.removeprefix("hash").removeprefix("-") or "256"
        if not dim.isdigit():
            raise ValueError(f"embedder `{name}` không hợp lệ; dùng `hash` hoặc `hash-<số chiều>`, ví dụ `hash-256`")
        return HashEmbedder(int(dim))
    return SentenceTransformerEmbedder(name)
