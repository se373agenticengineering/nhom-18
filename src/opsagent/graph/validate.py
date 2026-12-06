"""Bước `validate` của UC-01: kiểm `OpsRequest` bằng code, không dựa vào prompt.

Pydantic (`OpsRequest`) đã kiểm các ràng buộc cấu trúc của contracts §2 (route ⇔ missing_info,
single ⇒ 1 subtask, sop ⇒ không subtask, DAG). Ở đây kiểm phần cần catalog và giới hạn của UC-01 §3.
Thông điệp lỗi viết tiếng Anh vì được đưa lại cho model ở vòng tự sửa.
"""

from __future__ import annotations

from opsagent.core.schemas import OpsRequest
from opsagent.graph.catalog import Catalog

MAX_SUBTASKS = 6


def validate_request(req: OpsRequest, catalog: Catalog) -> list[str]:
    """Trả về danh sách lỗi; rỗng nghĩa là hợp lệ."""
    errors: list[str] = []

    if len(req.subtasks) > MAX_SUBTASKS:
        errors.append(f"at most {MAX_SUBTASKS} subtasks per request, got {len(req.subtasks)}")
    if req.route == "multi" and len(req.subtasks) < 2:
        errors.append("route 'multi' requires at least 2 subtasks; use 'single' for one subtask")
    if req.route in ("reject", "ask_user") and req.subtasks:
        msg = f"route '{req.route}' must not have subtasks"
        if req.route == "ask_user":  # không gợi ý cho reject: yêu cầu bị từ chối không được thành việc giao
            msg += "; if they can run, keep them, use 'single' or 'multi' and leave missing_info empty"
        errors.append(msg)

    for s in req.subtasks:
        actions = catalog.get(s.department)
        if actions is None:
            errors.append(f"subtask {s.id}: department '{s.department}' has no actions available")
            continue
        spec = actions.get(s.action)
        if spec is None:
            allowed = ", ".join(sorted(actions))
            errors.append(f"subtask {s.id}: unknown action '{s.action}' for {s.department}; allowed: {allowed}")
            continue
        missing = spec.required_inputs - set(s.inputs)
        if missing:
            errors.append(f"subtask {s.id}: missing inputs {sorted(missing)} for {s.department}.{s.action}")
        unknown = set(s.inputs) - set(spec.inputs)
        if unknown:
            errors.append(f"subtask {s.id}: unknown inputs {sorted(unknown)} for {s.department}.{s.action}")

    used = {s.department for s in req.subtasks}
    if used and set(req.departments) != used:
        errors.append(f"departments {sorted(set(req.departments))} must equal subtask departments {sorted(used)}")

    return errors
