"""Dữ liệu cho màn hình sơ đồ đội agent (#74).

Đọc thẳng `agents/<dept>/agent.yaml`, không giữ bản sao cấu hình nào khác.
"""

import logging
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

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

# Phòng ban khung chờ, không thuộc UC đã nộp của đồ án: giao diện ghi rõ thay vì báo "chưa cấu hình".
OUT_OF_SCOPE_DEPARTMENTS = frozenset({"marketing", "cs"})


def _names(items: Any) -> list[str]:
    """`actions`, `tools`, `skills` trong agent.yaml là danh sách chuỗi hoặc mapping có `name`.

    Một chuỗi đơn (viết nhầm thay cho danh sách) được coi là danh sách một mục, không bị duyệt từng ký tự.
    """
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list | tuple):
        return []
    out = []
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            out.append(str(item["name"]))
        elif isinstance(item, str):
            out.append(item)
    return out


def agent_status(config: dict[str, Any], prompt_exists: bool) -> str:
    """`ready`: có prompt và có việc để làm (action hoặc tool); `incomplete`: thiếu một trong hai."""
    has_work = bool(_names(config.get("actions")) or _names(config.get("tools")))
    return "ready" if prompt_exists and has_work else "incomplete"


def _entry(folder: Path, department: str, **fields: Any) -> dict[str, Any]:
    """Mọi entry, kể cả entry lỗi, có đủ bộ khoá để giao diện và test không phải kiểm từng khoá."""
    return {
        "name": folder.name,
        "department": department,
        "department_name": DEPARTMENT_NAMES.get(department, department),
        "description": "",
        "actions": [],
        "tools": [],
        "approval_tools": [],
        "skills": [],
        "prompt_exists": False,
        "out_of_scope": False,
        "status": "error",
        "error": None,
        "config_path": f"agents/{folder.name}/agent.yaml",
        **fields,
    }


def _prompt_file(folder: Path, value: Any) -> Path | None:
    """Đường dẫn prompt phải nằm trong thư mục agent; trỏ ra ngoài (tuyệt đối, `..`) thì coi như thiếu prompt."""
    path = (folder / str(value or "prompt.md")).resolve()
    return path if path.is_relative_to(folder.resolve()) else None


def load_agent_team(agents_dir: Path | str = AGENTS_DIR) -> list[dict[str, Any]]:
    team = []
    for config_path in sorted(Path(agents_dir).glob("*/agent.yaml")):
        folder = config_path.parent
        try:
            config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if not isinstance(config, dict):
                raise ValueError("agent.yaml không phải mapping")
        except (OSError, ValueError, yaml.YAMLError) as exc:
            # Chi tiết lỗi có đường dẫn tuyệt đối và trích đoạn file: chỉ ghi log, không trả qua API.
            log.warning("không đọc được %s: %s", config_path, exc)
            team.append(_entry(folder, folder.name, error=f"Không đọc được agent.yaml ({type(exc).__name__})"))
            continue
        department = str(config.get("department") or folder.name)
        raw_description = config.get("description")
        description = raw_description.strip() if isinstance(raw_description, str) else ""
        prompt_file = _prompt_file(folder, config.get("prompt_file"))
        prompt_exists = prompt_file is not None and prompt_file.is_file()
        team.append(
            _entry(
                folder,
                department,
                name=str(config.get("name") or folder.name),
                description="" if description.upper().startswith("TODO") else description,
                actions=_names(config.get("actions")),
                tools=_names(config.get("tools")),
                approval_tools=_names(config.get("approval_tools")),
                skills=_names(config.get("skills")),
                prompt_exists=prompt_exists,
                status=agent_status(config, prompt_exists),
                out_of_scope=department in OUT_OF_SCOPE_DEPARTMENTS,
            )
        )
    # Orchestrator đứng đầu sơ đồ, các phòng ban theo thứ tự tên.
    return sorted(team, key=lambda a: (a["department"] != "orchestrator", a["department"]))
