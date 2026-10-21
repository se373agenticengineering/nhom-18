"""Ghi transcript mỗi session ra JSONL: <log_dir>/<session_id>.jsonl, mỗi dòng một event hoặc message.

Dùng để debug, lấy số liệu cho báo cáo và phát lại session dài (B1). Không bao giờ ghi API key.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


class TranscriptWriter:
    def __init__(self, log_dir: str | Path, session_id: str):
        self.path = Path(log_dir) / f"{session_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, kind: str, payload: dict[str, Any]) -> None:
        line = {"ts": datetime.now().isoformat(timespec="milliseconds"), "kind": kind, **payload}
        with self.path.open("a", encoding="utf-8", errors="backslashreplace") as f:
            f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")


def read_transcript(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
