"""Nhận diện yêu cầu lập lịch báo cáo định kỳ (UC-06) trước khi vào router."""

from __future__ import annotations

import re

from opsagent.rag.bm25 import strip_accents


def is_schedule_request(message: str) -> bool:
    """Nhận diện câu yêu cầu tạo lịch báo cáo định kỳ (UC-06) trên chat/Telegram."""
    plain = strip_accents(message).lower()
    explicit_create = any(k in plain for k in ("lap lich", "tao lich", "dat lich", "len lich"))
    is_policy_question = any(
        k in plain
        for k in (
            "quy dinh",
            "quy che",
            "chinh sach",
            "huong dan",
            "sop",
            "the nao",
            "nhu the nao",
            "ra sao",
            "la gi",
            "bao nhieu",
            "o dau",
        )
    )
    if is_policy_question and not explicit_create:
        return False
    has_freq = (
        explicit_create
        or any(
            k in plain
            for k in (
                "hang tuan",
                "hang ngay",
                "hang thang",
                "dinh ky",
                "moi sang",
                "moi ngay",
                "moi tuan",
            )
        )
        or bool(re.search(r"\b(cu|moi)\s+\d+\s*(phut|gio|tieng)\b", plain))
    )
    has_action = explicit_create or any(
        k in plain for k in ("gui ", "nhac ", "tu dong", "chay lich", "bao cao tu dong")
    )
    has_report = any(k in plain for k in ("bao cao", "gui ", "nhac ", "ton kho", "doanh thu", "cong no", "nghi phep"))
    return has_freq and has_action and has_report
