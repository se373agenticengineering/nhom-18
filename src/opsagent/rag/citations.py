"""Kiểm trích dẫn trong câu trả lời bằng code, không nhờ LLM tự chấm.

Lỗi trả về viết tiếng Anh vì được đưa lại cho model để sửa (AGENTS.md, mục ngôn ngữ trong prompt).
"""

from __future__ import annotations

import re

from opsagent.rag.bm25 import strip_accents, tokenize
from opsagent.rag.schemas import KbChunk

CITATION_RE = re.compile(r"\[([A-Za-z0-9][A-Za-z0-9-]*) §(\d+(?:\.\d+){0,2})\]")
# Trích dẫn bị LLM đặt sau dấu chấm ("... 12 ngày. [doc §1.1]") được kéo về trước dấu chấm.
TRAILING_CITES_RE = re.compile(r"([.!?])\s*((?:\[[^\]\n]+ §[^\]\n]+\]\s*)+)")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*%?")
THOUSANDS_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*(?![\d.,]\d)")
# Viết tắt hay gặp mà dấu chấm không kết thúc câu.
ABBREVIATIONS = ("TP.", "Q.", "P.", "TS.", "ThS.", "vd.", "VD.")
# Câu duy nhất được phép không có trích dẫn: báo phần không tìm thấy, đúng mẫu trong prompt và không chứa số.
NOT_FOUND_RE = re.compile(r"khong tim thay thong tin ve [^,;:]+?\.?")
# Có các từ nối này thì câu đã kèm thêm một ý khác ngoài việc báo không tìm thấy.
CONNECTIVES = frozenset("nen vi nhung neu vay tuy".split())
LIST_MARKER_RE = re.compile(r"^\s*(?:\d{1,2}[.)]|[-*•])\s+")
NEGATIONS = ("khong", "chua", "cam")
MIN_CLAIM_WORDS = 5
# Câu "không khớp" khi vừa ít cặp âm tiết trùng với đoạn được trích, vừa có nhiều từ nội dung không có trong đoạn.
# Dùng một tiêu chí riêng lẻ thì hoặc bỏ lọt câu bịa, hoặc chặn nhầm câu LLM viết lại cho tự nhiên.
MIN_OVERLAP = 0.35
MAX_NOVEL_WORDS = 2
# Từ chức năng và từ dẫn chung chung, không mang nội dung để so với tài liệu.
STOPWORDS = frozenset(
    "va la cua co duoc thi khi neu se bi cho voi tu den trong nay do mot cac nhung phai can ra vao "
    "muc dieu khoan theo quy dinh tai lieu huong dan van ban noi bo ve vay dung nhu sau ngoai truong hop".split()
)


def normalize_ref(doc_id: str, section: str) -> tuple[str, str]:
    """Mã tài liệu viết thường; mục 3 cấp `2.1.3` quy về `2.1` vì chunk chỉ chia tới cấp n.m."""
    return doc_id.lower(), ".".join(section.split(".")[:2])


def find_citations(text: str) -> list[tuple[str, str]]:
    return [normalize_ref(d, s) for d, s in CITATION_RE.findall(text)]


def resolve(ref: tuple[str, str], context: list[KbChunk]) -> list[KbChunk]:
    """Các chunk trong context mà một trích dẫn trỏ tới.

    `§n.m` khớp đúng mục đó (kể cả các phần `-k` của mục bị cắt). `§n` trỏ cả Điều n: khớp
    phần mở đầu và mọi mục n.x có trong context.
    """
    doc_id, section = ref
    same_doc = [c for c in context if c.doc_id == doc_id]
    if "." in section:
        return [c for c in same_doc if c.section == section]
    return [c for c in same_doc if c.section == section or c.section.startswith(section + ".")]


def split_sentences(text: str) -> list[str]:
    text = TRAILING_CITES_RE.sub(lambda m: " " + m.group(2).strip() + m.group(1), text)
    sentences, start = [], 0
    for m in re.finditer(r"[.!?](?=\s)|\n+", text):
        piece = text[start : m.end()]
        if m.group().startswith(".") and (
            piece.rstrip().endswith(ABBREVIATIONS) or re.fullmatch(r"\s*\d{1,2}\.", piece)
        ):
            continue  # viết tắt, hoặc số thứ tự đầu dòng của danh sách "1. ..."
        sentences.append(piece.strip())
        start = m.end()
    sentences.append(text[start:].strip())
    return [LIST_MARKER_RE.sub("", s) for s in sentences if s]


def is_not_found(sentence: str) -> bool:
    """Câu chỉ báo không tìm thấy, đúng mẫu "Không tìm thấy thông tin về <chủ đề>.", không số, không kèm ý khác."""
    plain = " ".join(_plain(sentence).split())
    if not NOT_FOUND_RE.fullmatch(plain) or NUMBER_RE.search(plain):
        return False
    topic = plain.removeprefix("khong tim thay thong tin ve ").rstrip(".").split()
    return not CONNECTIVES.intersection(topic)


def _plain(text: str) -> str:
    return strip_accents(CITATION_RE.sub(" ", text))


def _numbers(text: str) -> set[str]:
    """Số đã chuẩn hoá: bỏ dấu phân cách hàng nghìn (1.000.000 = 1000000), dấu thập phân phẩy thành chấm."""
    text = THOUSANDS_RE.sub(lambda m: re.sub(r"[.,]", "", m.group()), text)
    return {n.replace(",", ".").rstrip(".") for n in NUMBER_RE.findall(text)}


def _bigrams(text: str) -> list[tuple[str, str]]:
    """Cặp 2 âm tiết liền nhau (đã bỏ dấu). Âm tiết đơn lẻ tiếng Việt trùng nhau quá dễ, cặp thì gần với "từ" hơn."""
    words = [t for t in tokenize(CITATION_RE.sub(" ", text)) if "-" not in t]
    return list(zip(words, words[1:], strict=False))


def _negations(text: str) -> set[str]:
    # "Không, ..." ở đầu câu là câu trả lời có/không, không phải phủ định nội dung.
    words = set(re.findall(r"\w+", re.sub(r"^\s*(khong|co)\s*,", " ", _plain(text))))
    return {w for w in NEGATIONS if w in words}


def validate_answer(answer: str, context: list[KbChunk]) -> list[str]:
    """Trả danh sách lỗi; rỗng là đạt. Kiểm từng câu:

    - câu có số, hoặc đủ dài, phải có trích dẫn; ngoại lệ duy nhất là câu "Không tìm thấy thông tin về ..." không có số;
    - trích dẫn phải trỏ tới chunk có trong context;
    - mọi con số phải có trong đoạn được trích (tính cả version và năm hiệu lực của tài liệu);
    - câu không được vừa ít cặp âm tiết trùng (< 35%) vừa có hơn 2 từ nội dung không có trong đoạn được trích;
    - từ phủ định (không, chưa, cấm) trong câu phải có trong đoạn được trích;
    - trích bản `superseded` thì câu phải nói "đã hết hiệu lực".
    """
    errors = []
    for sentence in split_sentences(answer):
        refs = find_citations(sentence)
        claim = CITATION_RE.sub(" ", sentence)
        has_number = bool(NUMBER_RE.search(claim))
        if not refs:
            if is_not_found(sentence):
                continue
            if has_number or len(claim.split()) >= MIN_CLAIM_WORDS:
                errors.append(f"sentence has no citation: {sentence[:80]!r}")
            continue

        cited: list[KbChunk] = []
        for ref in refs:
            chunks = resolve(ref, context)
            if not chunks:
                errors.append(f"citation [{ref[0]} §{ref[1]}] is not in the provided documents")
            cited += chunks
        if not cited:
            continue

        cited_text = " ".join(
            f"{' '.join(c.heading_path)} {c.text} {c.version} {c.effective_date.year} {c.effective_date.isoformat()}"
            for c in cited
        )
        missing = _numbers(claim) - _numbers(cited_text)
        if missing:
            errors.append(f"numbers {sorted(missing)} are not in the cited passage: {sentence[:80]!r}")
        pairs = _bigrams(claim)
        if pairs:
            source = set(_bigrams(cited_text))
            overlap = sum(p in source for p in pairs) / len(pairs)
            source_words = set(tokenize(cited_text))
            novel = {w for w in tokenize(claim) if w not in source_words and w not in STOPWORDS and not w.isdigit()}
            if overlap < MIN_OVERLAP and len(novel) > MAX_NOVEL_WORDS:
                errors.append(f"sentence does not match the cited passage: {sentence[:80]!r}")
        extra_negations = _negations(claim) - set(re.findall(r"\w+", _plain(cited_text)))
        if extra_negations:
            errors.append(f"negation {sorted(extra_negations)} is not in the cited passage: {sentence[:80]!r}")
        if any(c.status == "superseded" for c in cited) and "het hieu luc" not in _plain(sentence):
            errors.append(f"cites a superseded document without saying it is no longer in force: {sentence[:80]!r}")
    return errors
