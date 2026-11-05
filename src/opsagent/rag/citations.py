"""Kiểm trích dẫn trong câu trả lời bằng code, không nhờ LLM tự chấm."""

from __future__ import annotations

import re

from opsagent.rag.bm25 import strip_accents, tokenize
from opsagent.rag.schemas import KbChunk

CITATION_RE = re.compile(r"\[([a-z0-9][a-z0-9-]*) §(\d+(?:\.\d+)?)\]")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*%?")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
# Câu ngắn hơn ngần này từ (chào, nối ý) không bắt buộc có trích dẫn.
MIN_CLAIM_WORDS = 5
# Câu báo phần không tìm thấy là câu không khẳng định gì, không cần trích dẫn.
NOT_FOUND_RE = re.compile(r"khong tim thay|khong co thong tin|chua co quy dinh|khong de cap")


def find_citations(text: str) -> list[tuple[str, str]]:
    return CITATION_RE.findall(text)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".").rstrip(".") for n in NUMBER_RE.findall(text)}


def _bigrams(text: str) -> set[tuple[str, str]]:
    """Cặp 2 âm tiết liền nhau (đã bỏ dấu). Âm tiết đơn lẻ tiếng Việt trùng nhau quá dễ, cặp thì gần với "từ" hơn."""
    words = [t for t in tokenize(CITATION_RE.sub(" ", text)) if "-" not in t]
    return set(zip(words, words[1:], strict=False))


def validate_answer(answer: str, context: list[KbChunk]) -> list[str]:
    """Trả danh sách lỗi; rỗng là đạt.

    Với từng câu: câu đủ dài phải có ít nhất một trích dẫn; mọi trích dẫn phải trỏ tới
    chunk có trong context; mọi con số trong câu phải xuất hiện trong chunk được trích;
    câu và chunk được trích phải có ít nhất một cặp âm tiết chung.
    """
    by_ref = {(c.doc_id, c.section): c for c in context}
    for c in context:
        by_ref.setdefault((c.doc_id, c.section.split(".")[0]), c)

    errors = []
    for sentence in (s.strip() for s in SENTENCE_RE.split(answer)):
        if not sentence:
            continue
        refs = find_citations(sentence)
        if not refs:
            if len(sentence.split()) >= MIN_CLAIM_WORDS and not NOT_FOUND_RE.search(strip_accents(sentence)):
                errors.append(f"câu thiếu trích dẫn: {sentence[:80]!r}")
            continue
        cited = []
        for doc_id, section in refs:
            chunk = by_ref.get((doc_id, section))
            if chunk is None:
                errors.append(f"trích dẫn [{doc_id} §{section}] không có trong tài liệu được cung cấp")
            else:
                cited.append(chunk)
        if not cited:
            continue
        cited_text = " ".join(" ".join(c.heading_path) + " " + c.text for c in cited)
        missing = _numbers(CITATION_RE.sub(" ", sentence)) - _numbers(cited_text)
        if missing:
            errors.append(f"số {sorted(missing)} không có trong đoạn được trích: {sentence[:80]!r}")
        if not _bigrams(sentence) & _bigrams(cited_text):
            errors.append(f"câu không khớp nội dung đoạn được trích: {sentence[:80]!r}")
    return errors
