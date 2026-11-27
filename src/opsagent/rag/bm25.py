from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

CODE_RE = re.compile(r"[a-z]+(?:-[a-z]+)*-\d+")
WORD_RE = re.compile(r"\w+")


def strip_accents(text: str) -> str:
    text = text.lower().replace("đ", "d")
    return unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode()


def tokenize(text: str) -> list[str]:
    """Tách từ sau khi bỏ dấu, nên "gửi xe" và "gui xe" cho cùng token.

    Mã văn bản như `QT-FIN-02` hay SKU như `milk_fresh` được giữ thêm thành một
    token nguyên khối, để câu hỏi chứa đúng mã khớp mạnh hơn từng mảnh lẻ.
    """
    plain = strip_accents(text)
    return WORD_RE.findall(plain) + CODE_RE.findall(plain)


class Bm25:
    """Okapi BM25 trên một danh sách văn bản cố định."""

    def __init__(self, docs: list[str], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(d)) for d in docs]
        self.lens = [sum(tf.values()) for tf in self.tfs]
        self.avg_len = sum(self.lens) / len(self.lens) if self.lens else 0.0
        df = Counter(term for tf in self.tfs for term in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        terms = set(tokenize(query))
        out = []
        for tf, length in zip(self.tfs, self.lens, strict=True):
            s = 0.0
            for t in terms:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * length / self.avg_len))
            out.append(s)
        return out
