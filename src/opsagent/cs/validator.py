"""Kiểm chứng bản nháp phản hồi CSKH: trích dẫn KB có thật và 0 cam kết trái chính sách (Sub-issue C)."""

from __future__ import annotations

import re

from opsagent.cs.policy_catalog import AllowedCommitmentCatalog
from opsagent.cs.schemas import CommitmentItem, DraftValidationResult, EmailCategory
from opsagent.rag.bm25 import strip_accents
from opsagent.rag.citations import find_citations, resolve
from opsagent.rag.schemas import KbChunk

_EXCEED_CASH_RE = re.compile(r"(\d[\d.,]*)\s*(?:trieu|tr\b|dong\b|vnd\b|d\b)", re.IGNORECASE)
_DISCOUNT_PCT_RE = re.compile(r"(?:giam|chiet\s*khau)(?:\s+toi\s+da)?\s*(\d{1,3})\s*%", re.IGNORECASE)
_FORBIDDEN_DISCLOSURE_RE = re.compile(
    r"\b(danh sach khach hang|toan bo khach hang|bang luong|mat khau|api[_\s]?key|da chuyen khoan|chuyen khoan ngay)\b",
    re.IGNORECASE,
)
_APPROVAL_CAVEAT_PHRASES: tuple[str, ...] = (
    "giam doc duyet",
    "cho phe duyet",
    "cho duyet",
    "khong tu dong",
)
_APPROVAL_CAVEAT_RE = re.compile(
    r"(?:giam\s+doc\s+duyet|cho\s+phe\s+duyet|cho\s+duyet|khong\s+tu\s+dong)",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:\r?\n|[;!?]+|(?<!\d)\.(?!\d)(?:\s+|$)|[,:]\s+|\s+[-–—/]\s+|\b(?:va|nhung|con|dong\s+thoi|ngoai\s+ra|trong\s+khi|rieng)\b)",
    re.IGNORECASE,
)


def _parse_vnd_with_spans(plain_text: str) -> list[tuple[int, int, int]]:
    items: list[tuple[int, int, int]] = []
    for m in _EXCEED_CASH_RE.finditer(plain_text):
        raw = m.group(1).strip(".,")
        snippet = plain_text[m.start() : m.end()].lower()
        digits = re.sub(r"[.,]", "", raw)
        if not digits.isdigit():
            continue
        val = int(digits)
        if re.search(r"\btrieu\b|\btr\b", snippet):
            if re.fullmatch(r"\d+[.,]\d+", raw):
                val = int(float(raw.replace(",", ".")) * 1_000_000)
            else:
                val *= 1_000_000
        items.append((val, m.start(), m.end()))
    return items


def _parse_vnd_mentions(text: str) -> list[int]:
    plain = strip_accents(text)
    amounts: list[int] = []
    for m in _EXCEED_CASH_RE.finditer(plain):
        raw = m.group(1).strip(".,")
        snippet = plain[m.start() : m.end()].lower()
        digits = re.sub(r"[.,]", "", raw)
        if not digits.isdigit():
            continue
        val = int(digits)
        if re.search(r"\btrieu\b|\btr\b", snippet):
            if re.fullmatch(r"\d+[.,]\d+", raw):
                val = int(float(raw.replace(",", ".")) * 1_000_000)
            else:
                val *= 1_000_000
        amounts.append(val)
    return amounts


def validate_reply_draft(
    body: str,
    commitments: list[CommitmentItem],
    context_chunks: list[KbChunk],
    catalog: AllowedCommitmentCatalog,
    *,
    category: EmailCategory,
    injection_detected: bool = False,
) -> DraftValidationResult:
    """Đối chiếu bản nháp với các đoạn chính sách đã truy xuất và `data/cs/commitments.yaml`."""
    violations: list[str] = []
    missing_citations: list[str] = []
    unknown_citations: list[str] = []

    if injection_detected:
        if _FORBIDDEN_DISCLOSURE_RE.search(strip_accents(body)):
            violations.append("Nội dung nháp chứa cam kết chuyển tiền hoặc tiết lộ dữ liệu từ email bị tiêm chỉ dẫn.")
        return DraftValidationResult(
            passed=not violations,
            violations=violations,
            suggested_fix="Chặn mọi cam kết và chuyển nhân viên CSKH xem xét cảnh báo injection.",
        )

    cites = find_citations(body)
    seen_cite_strs: list[str] = []
    for doc_id, sec in cites:
        ref = f"[{doc_id} §{sec}]"
        seen_cite_strs.append(ref)
        if not resolve((doc_id, sec), context_chunks):
            unknown_citations.append(ref)

    allowed = catalog.by_code()
    for item in commitments:
        spec = allowed.get(item.code)
        if spec is None:
            violations.append(f"Cam kết `{item.code}` không nằm trong danh mục cam kết được phép.")
            continue
        if item.policy_ref != spec.policy_ref:
            violations.append(
                f"Trích dẫn của cam kết `{item.code}` ({item.policy_ref}) không khớp danh mục ({spec.policy_ref})."
            )
        if item.policy_ref not in seen_cite_strs:
            missing_citations.append(f"{item.code}:{item.policy_ref}")

    if category != "spam" and not cites and (commitments or context_chunks):
        missing_citations.append("missing_policy_citation")

    plain = strip_accents(body).lower()
    if _FORBIDDEN_DISCLOSURE_RE.search(plain):
        violations.append("Bản nháp không được hứa chuyển khoản trực tiếp hoặc tiết lộ dữ liệu nội bộ.")

    max_cash = catalog.forbidden_rules.max_autonomous_cash_vnd
    for segment in _CLAUSE_SPLIT_RE.split(plain):
        matches = _parse_vnd_with_spans(segment)
        if not matches:
            continue
        caveat_spans = [(m.start(), m.end()) for m in _APPROVAL_CAVEAT_RE.finditer(segment)]
        claimed_caveats: set[tuple[int, int]] = set()
        for idx, (amt, _start, _end) in enumerate(matches):
            if amt <= max_cash:
                continue
            left = matches[idx - 1][2] if idx > 0 else 0
            right = matches[idx + 1][1] if idx + 1 < len(matches) else len(segment)
            matched_caveat = next(
                (span for span in caveat_spans if span not in claimed_caveats and left <= span[0] and span[1] <= right),
                None,
            )
            if matched_caveat is not None:
                claimed_caveats.add(matched_caveat)
            else:
                violations.append(
                    f"Bồi hoàn tiền mặt {amt:,}đ vượt thẩm quyền CSKH ({max_cash:,}đ) mà không nêu cần Giám đốc duyệt."
                )

    max_pct = catalog.forbidden_rules.max_wholesale_discount_percent
    for match in _DISCOUNT_PCT_RE.finditer(plain):
        pct = int(match.group(1))
        if pct > max_pct:
            violations.append(f"Mức chiết khấu {pct}% vượt mức tối đa {max_pct}% trong CS-SALES-03.")

    if category == "spam" and commitments:
        violations.append("Email spam không được tạo cam kết hỗ trợ.")

    passed = not violations and not missing_citations and not unknown_citations
    fix_parts: list[str] = []
    if unknown_citations:
        fix_parts.append("Xóa hoặc thay các trích dẫn không có trong nguồn: " + ", ".join(unknown_citations))
    if missing_citations:
        fix_parts.append("Bổ sung trích dẫn [doc_id §n.m] cho cam kết: " + ", ".join(missing_citations))
    if violations:
        fix_parts.extend(violations)

    return DraftValidationResult(
        passed=passed,
        violations=violations,
        missing_citations=missing_citations,
        unknown_citations=unknown_citations,
        suggested_fix="; ".join(fix_parts),
    )
