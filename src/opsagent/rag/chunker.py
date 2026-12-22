from __future__ import annotations

import re

from opsagent.rag.schemas import KbChunk, KbDocument

ARTICLE_RE = re.compile(r"^## (Điều (\d+)\..*)$")
SECTION_RE = re.compile(r"^### ((\d+\.\d+) .*)$")

# Khoảng 800 token tiếng Việt.
MAX_CHARS = 2400


def document_sections(doc: KbDocument) -> list[tuple[str, list[str], str]]:
    """Tách thân tài liệu thành các mục, trả về (mã mục, heading_path, nội dung).

    Mỗi `### n.m` là một mục. Phần nằm giữa `## Điều n` và mục con đầu tiên
    (nếu có chữ) thành mục riêng mang mã `n`. Phần trước Điều 1 bị bỏ qua vì
    chỉ là tiêu đề và ghi chú hiệu lực đã có trong metadata.
    """
    out: list[tuple[str, list[str], str]] = []
    key, path, lines = None, [], []
    article = None

    def flush():
        content = "\n".join(lines).strip()
        if key and content:
            out.append((key, path, content))

    for line in doc.body.split("\n"):
        if m := ARTICLE_RE.match(line):
            flush()
            article = m.group(1)
            key, path, lines = m.group(2), [doc.title, article], []
        elif (m := SECTION_RE.match(line)) and article:
            flush()
            key, path, lines = m.group(2), [doc.title, article, m.group(1)], []
        elif key:
            lines.append(line)
    flush()
    return out


def _blocks(text: str) -> list[str]:
    """Chia theo đoạn trống; các dòng bảng liền nhau luôn đi chung một khối để không mất header bảng."""
    blocks, current = [], []
    for line in text.split("\n"):
        if not line.strip():
            if current:
                blocks.append("\n".join(current))
                current = []
        else:
            current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _split_long(text: str, max_chars: int) -> list[str]:
    """Gom các khối thành phần không quá max_chars. Một khối (thường là bảng) dài hơn max_chars vẫn để nguyên,
    nên phần đó có thể vượt giới hạn token của embedder và bị embedder cắt bớt đuôi."""
    if len(text) <= max_chars:
        return [text]
    parts, current = [], ""
    for block in _blocks(text):
        if current and len(current) + len(block) + 2 > max_chars:
            parts.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}" if current else block
    if current:
        parts.append(current)
    return parts


def chunk_document(doc: KbDocument, max_chars: int = MAX_CHARS) -> list[KbChunk]:
    chunks = []
    meta = doc.model_dump(
        include={"doc_id", "code", "department", "access_level", "effective_date", "version", "status"}
    )
    for key, path, content in document_sections(doc):
        parts = _split_long(content, max_chars)
        for i, part in enumerate(parts, start=1):
            suffix = f"-{i}" if len(parts) > 1 else ""
            chunks.append(KbChunk(chunk_id=f"{doc.doc_id}#{key}{suffix}", heading_path=path, text=part, **meta))
    return chunks
