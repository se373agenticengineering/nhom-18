"""Dữ liệu cho màn hình sơ đồ đội agent (#74).

Đọc thẳng `agents/<dept>/agent.yaml`, không giữ bản sao cấu hình nào khác.
"""

from pathlib import Path
from typing import Any

import yaml

AGENTS_DIR = Path(__file__).resolve().parents[3] / "agents"
DEPARTMENT_NAMES = {
    "orchestrator": "Điều phối",
    "hr": "Nhân sự",
    "finance": "Kế toán",
    "ops": "Vận hành",
    "sales": "Kinh doanh",
    "marketing": "Tiếp thị",
    "cs": "Chăm sóc khách hàng",
}


def _names(items: Any) -> list[str]:
    """`actions`, `tools`, `skills` trong agent.yaml có thể là chuỗi hoặc mapping có `name`."""
    out = []
    for item in items or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]))
        elif isinstance(item, str):
            out.append(item)
    return out


def agent_status(config: dict[str, Any], prompt_exists: bool) -> str:
    """`ready`: có prompt và có việc để làm (action hoặc tool); `incomplete`: thiếu một trong hai."""
    has_work = bool(_names(config.get("actions")) or _names(config.get("tools")))
    return "ready" if prompt_exists and has_work else "incomplete"


def load_agent_team(agents_dir: Path | str = AGENTS_DIR) -> list[dict[str, Any]]:
    team = []
    for config_path in sorted(Path(agents_dir).glob("*/agent.yaml")):
        folder = config_path.parent
        try:
            config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if not isinstance(config, dict):
                raise ValueError("agent.yaml không phải mapping")
        except (OSError, ValueError, yaml.YAMLError) as exc:
            team.append({"name": folder.name, "department": folder.name, "status": "error", "error": str(exc)})
            continue
        department = str(config.get("department") or folder.name)
        description = str(config.get("description") or "").strip()
        prompt_file = folder / str(config.get("prompt_file") or "prompt.md")
        team.append(
            {
                "name": str(config.get("name") or folder.name),
                "department": department,
                "department_name": DEPARTMENT_NAMES.get(department, department),
                "description": "" if description.upper() == "TODO" else description,
                "actions": _names(config.get("actions")),
                "tools": _names(config.get("tools")),
                "approval_tools": _names(config.get("approval_tools")),
                "skills": _names(config.get("skills")),
                "prompt_exists": prompt_file.is_file(),
                "status": agent_status(config, prompt_file.is_file()),
                "config_path": f"agents/{folder.name}/agent.yaml",
            }
        )
    # Orchestrator đứng đầu sơ đồ, các phòng ban theo thứ tự tên.
    return sorted(team, key=lambda a: (a["department"] != "orchestrator", a["department"]))
