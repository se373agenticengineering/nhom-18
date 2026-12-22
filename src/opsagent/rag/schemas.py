from __future__ import annotations

import json
from datetime import date
from typing import Literal

from pydantic import BaseModel

from opsagent.core.schemas import AccessLevel, Department

DocStatus = Literal["active", "superseded"]


class KbDocument(BaseModel):
    doc_id: str
    title: str
    department: Department
    access_level: AccessLevel
    effective_date: date
    version: str
    status: DocStatus
    code: str | None = None
    supersedes: str | None = None
    superseded_by: str | None = None
    body: str


class KbChunk(BaseModel):
    chunk_id: str
    doc_id: str
    code: str | None = None
    heading_path: list[str]
    text: str
    department: Department
    access_level: AccessLevel
    effective_date: date
    version: str
    status: DocStatus

    @property
    def section(self) -> str:
        return self.chunk_id.split("#", 1)[1].split("-", 1)[0]

    def embed_text(self) -> str:
        prefix = f"{self.code} " if self.code else ""
        return prefix + " > ".join(self.heading_path) + "\n" + self.text

    def to_metadata(self) -> dict[str, str]:
        # Chroma không lưu được list hay None trong metadata nên heading_path ghi dạng JSON, code rỗng thay None.
        return {
            "doc_id": self.doc_id,
            "code": self.code or "",
            "heading_path": json.dumps(self.heading_path, ensure_ascii=False),
            "department": self.department,
            "access_level": self.access_level,
            "effective_date": self.effective_date.isoformat(),
            "version": self.version,
            "status": self.status,
        }

    def citation(self) -> str:
        return f"[{self.doc_id} §{self.section}]"

    @classmethod
    def from_store(cls, chunk_id: str, text: str, meta: dict) -> KbChunk:
        return cls(
            chunk_id=chunk_id,
            text=text,
            code=meta.get("code") or None,
            heading_path=json.loads(meta["heading_path"]),
            **{k: meta[k] for k in ("doc_id", "department", "access_level", "effective_date", "version", "status")},
        )


class KbHit(BaseModel):
    chunk: KbChunk
    score: float
    sources: list[Literal["bm25", "dense", "code"]]


class Citation(BaseModel):
    doc_id: str
    section: str
    quote: str


class KbAnswer(BaseModel):
    answer: str
    citations: list[Citation]
    abstained: bool
    suggested_department: Department | None = None
    used_superseded: bool = False
