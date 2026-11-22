"""Resolve a Telegram identity using an explicitly selected local mapping file.

A gateway must supply its ignored local path; this module never discovers or reads
real Telegram IDs during seeding. Roles come from the validated employee source.
"""

import json
from pathlib import Path

from scripts.seed import ROOT, load_data


def resolve_telegram_identity(channel_user_id: str, mapping_path: Path, source: Path = ROOT / "data/company") -> dict:
    mappings = json.loads(Path(mapping_path).read_text(encoding="utf-8"))["mappings"]
    employee_id = mappings.get(str(channel_user_id))
    employees = {e["employee_id"]: e for e in load_data(source)["employees"]}
    employee = employees.get(employee_id)
    if not employee or employee["status"] != "active":
        raise ValueError("Unknown or inactive Telegram employee mapping")
    return {
        "user_id": employee_id,
        "department": employee["department"],
        "role": employee["role"],
        "branch": employee["branch"],
        "channel": "telegram",
        "channel_user_id": str(channel_user_id),
    }
