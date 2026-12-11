"""Lớp thực thi action dùng chung cho nút bấm trên web và agent phòng ban.

Người dùng thao tác tay và trợ lý AI cùng gọi `ActionExecutor.run`, nên cùng đi qua
policy tầng 1 (`check_dispatch`) và tầng 2 (trong lớp tool), cùng ghi audit.
"""

from opsagent.actions.executor import ActionExecutor
from opsagent.actions.registry import REGISTRY, ActionSpec
from opsagent.actions.schemas import ActionResult

__all__ = ["REGISTRY", "ActionExecutor", "ActionResult", "ActionSpec"]
