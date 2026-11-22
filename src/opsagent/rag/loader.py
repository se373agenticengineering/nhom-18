from __future__ import annotations

import unicodedata
from pathlib import Path

import yaml

from opsagent.rag.schemas import KbDocument


def normalize_text(text: str) -> str:
    """Chuẩn hoá để cùng một file luôn cho cùng kết quả: Unicode NFC, xuống dòng LF, bỏ khoảng trắng cuối dòng."""
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip() + "\n"


def parse_document(text: str) -> KbDocument:
    text = normalize_text(text)
    if not text.startswith("---\n"):
        raise ValueError("thiếu frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("frontmatter không đóng")
    meta = yaml.safe_load(text[4:end]) or {}
    return KbDocument(**{k: v for k, v in meta.items() if k in KbDocument.model_fields}, body=text[end + 5 :])


def load_kb(kb_dir: Path) -> list[KbDocument]:
    docs = []
    for path in sorted(kb_dir.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            docs.append(parse_document(path.read_text(encoding="utf-8")))
        except Exception as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
    return docs
