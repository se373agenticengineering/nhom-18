"""Danh sách action của các agent phòng ban, đọc từ `agents/<dept>/agent.yaml` (contracts §10).

Dùng chung cho prompt của `classify` và bước `validate`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

AGENTS_DIR = Path(__file__).resolve().parents[3] / "agents"


@dataclass(frozen=True)
class ActionSpec:
    name: str
    # tên input -> kiểu khai trong yaml; kiểu chứa "None" là input tuỳ chọn
    inputs: dict[str, str] = field(default_factory=dict)
    # Vietnamese labels/help for user-facing form fields.
    field_metadata: dict[str, dict[str, object]] = field(default_factory=dict)

    @property
    def required_inputs(self) -> set[str]:
        return {k for k, t in self.inputs.items() if "None" not in str(t)}


Catalog = dict[str, dict[str, ActionSpec]]


def load_catalog(agents_dir: Path = AGENTS_DIR) -> Catalog:
    """Trả về {department: {action_name: ActionSpec}}; bỏ qua orchestrator và agent chưa khai action."""
    catalog: Catalog = {}
    for path in sorted(agents_dir.glob("*/agent.yaml")):
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        dept = cfg.get("department") or path.parent.name
        actions = cfg.get("actions") or []
        if dept == "orchestrator" or not actions:
            continue
        catalog[dept] = {
            a["name"]: ActionSpec(
                name=a["name"],
                inputs=dict(a.get("inputs") or {}),
                field_metadata=dict(a.get("fields") or {}),
            )
            for a in actions
        }
    return catalog


def render_catalog(catalog: Catalog) -> str:
    """Danh sách action dạng gọn để đưa vào prompt (tiếng Anh, tiết kiệm token)."""
    lines = []
    for dept, actions in catalog.items():
        lines.append(f"{dept}:")
        for a in actions.values():
            args = ", ".join(f"{k}: {t}" for k, t in a.inputs.items())
            lines.append(f"  - {a.name}({args})")
    return "\n".join(lines)


def render_field_metadata(catalog: Catalog) -> str:
    """Render máº«u/nhÃ£n tiáº¿ng Viá»‡t Ä‘á»ƒ model giáº£i thÃ­ch trÆ°á»ng cho ngÆ°á»i dÃ¹ng."""
    lines: list[str] = []
    for department, actions in catalog.items():
        for action in actions.values():
            if not action.field_metadata:
                continue
            lines.append(f"{department}.{action.name}:")
            for key, metadata in action.field_metadata.items():
                label = str(metadata.get("label_vi") or key)
                help_text = str(metadata.get("help_vi") or "")
                ask_text = str(metadata.get("ask_vi") or "")
                required = "báº¯t buá»™c" if metadata.get("required") else "tuá»³ chá»n"
                choices = metadata.get("choices") or []
                choice_text = ", ".join(
                    f"{item.get('label_vi')} ({item.get('value')})"
                    for item in choices
                    if isinstance(item, dict) and item.get("label_vi")
                )
                detail = f"  - {key}: {label} [{required}]"
                if help_text:
                    detail += f"; giáº£i thÃ­ch: {help_text}"
                if choice_text:
                    detail += f"; lá»±a chá»n: {choice_text}"
                if ask_text:
                    detail += f"; cÃ¢u há»i gá»£i Ã½: {ask_text}"
                lines.append(detail)
    return "\n".join(lines)
