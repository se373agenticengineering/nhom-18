from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel

Department = Literal["sales", "marketing", "hr", "finance", "cs", "ops"]
AccessLevel = Literal["public", "internal", "confidential"]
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
    body: str


class KbChunk(BaseModel):
    chunk_id: str
    doc_id: str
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
        return " > ".join(self.heading_path) + "\n" + self.text

    def to_metadata(self) -> dict[str, str]:
        return {
            "doc_id": self.doc_id,
            "heading_path": " > ".join(self.heading_path),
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
            heading_path=meta["heading_path"].split(" > "),
            **{k: meta[k] for k in ("doc_id", "department", "access_level", "effective_date", "version", "status")},
        )


class KbHit(BaseModel):
    chunk: KbChunk
    score: float
    sources: list[Literal["bm25", "dense"]]
