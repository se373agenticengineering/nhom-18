"""Danh sách action của các agent phòng ban, đọc từ `agents/<dept>/agent.yaml` (contracts §10).

Orchestrator chỉ được giao những action có trong catalog này; prompt của `classify`
và bước `validate` dùng chung một nguồn để không lệch nhau.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

AGENTS_DIR = Path(__file__).resolve().parents[3] / "agents"


@dataclass(frozen=True)
class ActionSpec:
    name: str
    # tên input -> kiểu khai trong yaml; kiểu chứa "None" là input tuỳ chọn
    inputs: dict[str, str] = field(default_factory=dict)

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
        catalog[dept] = {a["name"]: ActionSpec(name=a["name"], inputs=dict(a.get("inputs") or {})) for a in actions}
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


COMPANY_DIR = AGENTS_DIR.parent / "data" / "company"


@lru_cache(maxsize=4)
def render_reference(company_dir: Path = COMPANY_DIR) -> str:
    """Mã SKU, nhà cung cấp, chi nhánh từ seed để model ánh xạ tên trong tin nhắn sang mã.

    Thiếu file seed thì bỏ qua phần đó (chạy được trong test không có data).
    """

    def load(name: str) -> list[dict]:
        f = company_dir / f"{name}.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []

    parts = []
    if items := load("items"):
        parts.append("sku: " + "; ".join(f"{i['sku']}={i['name']}" for i in items))
    if sups := load("suppliers"):
        parts.append("supplier_id: " + "; ".join(f"{s['tax_code']}={s['name']}" for s in sups))
    if branches := load("branches"):
        parts.append("branch: " + "; ".join(f"{b['branch_id']}={b['name']}" for b in branches))
    return "\n".join(parts) or "(none)"
