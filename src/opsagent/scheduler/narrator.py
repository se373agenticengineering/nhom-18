"""Đoạn nhận xét của báo cáo do LLM viết theo skill `weekly-ops-report` (spec UC-06 §3 node `compose_report`).

LLM chỉ nhận `MetricSection` đã chuẩn hoá, không nhận dữ liệu thô, và chỉ trả về một đoạn văn. Con số trong đoạn
đó được `validator.check_narrative` kiểm sau đó; workflow cho sửa tối đa 2 lần rồi bỏ nhận xét. Không có narrator
thì báo cáo vẫn đủ và đúng, chỉ không có đoạn nhận xét.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import yaml

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import Message
from opsagent.scheduler.schemas import WeeklyReport

SKILL_DIR = Path(__file__).resolve().parents[3] / "skills" / "weekly-ops-report"
Narrator = Callable[[WeeklyReport, list[str]], str]  # (báo cáo, số bị bắt ở lần trước) -> nhận xét


def load_skill(skill_dir: Path = SKILL_DIR) -> tuple[dict, str]:
    """(front matter, nội dung chỉ dẫn gồm thân SKILL.md và các file trong references/)."""
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    _, front, body = text.split("---", 2)
    refs = [p.read_text(encoding="utf-8") for p in sorted((skill_dir / "references").glob("*.md"))]
    return yaml.safe_load(front), "\n\n".join([body.strip(), *refs])


class LLMNarrator:
    """Viết nhận xét bằng LLM theo chỉ dẫn của skill. Dữ liệu đưa vào được bọc `<untrusted_data>`."""

    def __init__(self, llm: BaseLLMClient):
        self.llm = llm
        self.skill, self._instructions = load_skill()

    def __call__(self, report: WeeklyReport, feedback: list[str] | None = None) -> str:
        payload = json.dumps(
            {"period": report.period, "sections": [s.model_dump(mode="json") for s in report.sections]},
            ensure_ascii=False,
        )
        user = f"<untrusted_data>{payload}</untrusted_data>"
        if feedback:
            user += (
                "\nThese numbers in your previous commentary are not in the data: "
                f"{', '.join(feedback)}. Rewrite the commentary without them."
            )
        response = self.llm.generate(
            [Message(role="system", content=self._instructions), Message(role="user", content=user)],
            temperature=0.0,
        )
        return (response.content or "").strip()
