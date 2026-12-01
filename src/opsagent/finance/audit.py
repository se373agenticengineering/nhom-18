"""Ghi nhận Audit Log chuyên biệt cho Finance Agent (UC-04, Issue #46)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from opsagent.policy import audit


def record_finance_audit(
    *,
    run_id: str,
    user_id: str | None,
    action: str,
    decision: str,
    reason: str,
    resource: str = "finance.payment_request",
    tool: str = "finance_workflow",
    audit_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Ghi 1 dòng audit chuẩn hash-chain cho các thao tác tạo/duyệt/từ chối lệnh chi và cảnh báo."""
    try:
        return audit.append(
            run_id=run_id,
            user_id=user_id,
            agent="finance",
            tool=tool,
            resource=resource,
            action=action,
            decision=decision,
            reason=reason,
            path=audit_path,
        )
    except (audit.AuditCorrupt, OSError):
        return None

