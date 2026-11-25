"""Validator coordination trace của UC-01 (tiêu chí 5): mỗi subtask có span đủ trường.

Span hợp lệ: `name == "agent:<dept>"`, con trực tiếp của span `dispatch`, có `agent`, `input`
(chứa `subtask.id`), `output` và `duration_ms` là số nguyên không âm.
"""

from __future__ import annotations

from typing import Any

REQUIRED = ("agent", "input", "output", "duration_ms")


def check_coordination_trace(spans: list[dict[str, Any]], subtask_ids: list[str]) -> list[str]:
    """Trả về danh sách vấn đề; rỗng nghĩa là trace đủ trường cho mọi subtask đã giao."""
    if not subtask_ids:
        return []
    dispatch = [s for s in spans if s.get("name") == "dispatch"]
    if len(dispatch) != 1:
        return [f"expected 1 dispatch span, got {len(dispatch)}"]
    root = dispatch[0].get("span_id")
    problems: list[str] = []
    seen: set[str] = set()
    for s in spans:
        if not str(s.get("name", "")).startswith("agent:"):
            continue
        sid = ((s.get("input") or {}).get("subtask") or {}).get("id", "?")
        seen.add(sid)
        if s.get("parent_span_id") != root:
            problems.append(f"{sid}: agent span is not a child of dispatch")
        for key in REQUIRED:
            if s.get(key) is None:
                problems.append(f"{sid}: missing {key}")
        d = s.get("duration_ms")
        if d is not None and (not isinstance(d, int) or d < 0):
            problems.append(f"{sid}: bad duration_ms {d!r}")
        if s.get("agent") and s["name"] != f"agent:{s['agent']}":
            problems.append(f"{sid}: name {s['name']} does not match agent {s['agent']}")
    # `subtask_ids` chỉ gồm subtask đã giao cho agent; subtask bị policy chặn hay bỏ qua không có span agent
    problems += [f"{sid}: no agent span" for sid in subtask_ids if sid not in seen]
    return problems
