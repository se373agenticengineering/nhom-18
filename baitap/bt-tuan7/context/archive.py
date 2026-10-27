"""Lưu raw tool output ra đĩa để rút khỏi active context mà vẫn đọc lại được."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_FAIL_LINE = re.compile(r"\b(FAILED|FAIL|ERROR|Exception|Traceback)\b")


@dataclass
class ArchiveEntry:
    id: str          # vd: "a_3f9c1e"
    tool: str
    n_lines: int
    n_tokens: int
    summary: str     # 1 dòng, sinh không cần LLM (vd: 3 dòng chứa ERROR đầu tiên)
    path: Path


def _fmt_tokens(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def summarize(content: str, max_items: int = 3) -> str:
    """Tóm tắt 1 dòng không cần LLM: số dòng FAILED/ERROR + vài dòng lỗi đầu tiên."""
    hits = [ln.strip() for ln in content.splitlines() if _FAIL_LINE.search(ln)]
    if not hits:
        first = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
        return first[:120]
    failed = [h for h in hits if "FAILED" in h]
    head = f"{len(failed)} FAILED: " if failed else f"{len(hits)} dòng lỗi: "
    items = [h[:100] for h in (failed or hits)[:max_items]]
    return head + "; ".join(items)


class Archive:
    def __init__(self, root: str | Path = "data/archive"):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._counter = 0

    def _new_id(self, tool: str, content: str, session_id: str) -> str:
        with self._lock:
            self._counter += 1
            seed = f"{session_id}|{tool}|{self._counter}|{time.time_ns()}|{len(content)}"
        return "a_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:6]

    def save(self, tool: str, content: str, session_id: str) -> ArchiveEntry:
        folder = self.root / (session_id or "default")
        folder.mkdir(parents=True, exist_ok=True)
        id = self._new_id(tool, content, session_id)
        while (folder / f"{id}.txt").exists():
            id = self._new_id(tool, content, session_id)
        path = folder / f"{id}.txt"
        path.write_text(content, encoding="utf-8", newline="")
        entry = ArchiveEntry(id=id, tool=tool, n_lines=len(content.splitlines()),
                             n_tokens=len(content) // 4, summary=summarize(content), path=path)
        meta = {"id": id, "tool": tool, "n_lines": entry.n_lines, "n_tokens": entry.n_tokens,
                "summary": entry.summary, "session_id": session_id, "created_at": time.time()}
        (folder / f"{id}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return entry

    def _find(self, id: str) -> Path | None:
        if not re.fullmatch(r"a_[0-9a-f]{6}", id or ""):
            return None
        return next(iter(self.root.glob(f"*/{id}.txt")), None)

    def load(self, id: str, start_line: int = 0, max_lines: int = 200) -> str:
        """Đọc lại raw output; start_line/max_lines để phân trang. Không thấy id -> KeyError."""
        path = self._find(id)
        if path is None:
            raise KeyError(f"không có archive '{id}'")
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        start = max(0, int(start_line))
        end = len(lines) if max_lines is None or max_lines <= 0 else start + int(max_lines)
        return "".join(lines[start:end])

    def grep(self, id: str, pattern: str, context: int = 2, max_matches: int = 50) -> str:
        """Các dòng khớp regex kèm `context` dòng ngữ cảnh, có số dòng (0-based, cùng hệ với start_line).
        Không thấy id -> KeyError; regex sai -> ValueError."""
        path = self._find(id)
        if path is None:
            raise KeyError(f"không có archive '{id}'")
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ValueError(f"regex không hợp lệ: {e}") from e
        lines = path.read_text(encoding="utf-8").splitlines()
        hits = [i for i, ln in enumerate(lines) if rx.search(ln)]
        if not hits:
            return f"0 dòng khớp /{pattern}/ trong {id} ({len(lines)} dòng)."
        shown = hits[:max_matches]
        blocks: list[tuple[int, int]] = []
        for i in shown:
            lo, hi = max(0, i - context), min(len(lines) - 1, i + context)
            if blocks and lo <= blocks[-1][1] + 1:
                blocks[-1] = (blocks[-1][0], hi)
            else:
                blocks.append((lo, hi))
        hit_set = set(shown)
        out = [f"{len(hits)} dòng khớp /{pattern}/ trong {id} ({len(lines)} dòng)"
               + (f", hiển thị {max_matches} đầu" if len(hits) > max_matches else "") + ":"]
        for lo, hi in blocks:
            out.append("--")
            out += [f"{'>' if i in hit_set else ' '}{i:>6}| {lines[i]}" for i in range(lo, hi + 1)]
        return "\n".join(out)

    def placeholder(self, entry: ArchiveEntry) -> str:
        """Chuỗi thay thế trong context, vd:
        [archived a_3f9c1e: run_tests, 7000 dòng ~52k tokens | 3 FAILED: test_refresh... | read_archive("a_3f9c1e")]"""
        return (f"[archived {entry.id}: {entry.tool}, {entry.n_lines} dòng ~{_fmt_tokens(entry.n_tokens)} tokens"
                f" | {entry.summary} | read_archive(\"{entry.id}\") hoặc read_archive(\"{entry.id}\", pattern=\"FAILED\")]")
