"""Machine checks for leave skill output; never execute arbitrary commands."""

from datetime import date
from decimal import Decimal, InvalidOperation

from .schemas import HRFailure, LeaveDecision


def validate_leave_decision(value):
    decision = LeaveDecision.model_validate(value)
    if decision.recommendation == "needs_info":
        if not decision.missing_info or decision.requested_days is not None:
            raise HRFailure(
                "validation_failed", "Incomplete decisions must identify missing fields"
            )
        return decision.model_dump()
    if (
        decision.missing_info
        or not decision.date_from
        or not decision.date_to
        or not decision.leave_type
        or not decision.session
    ):
        raise HRFailure(
            "validation_failed", "A proposal needs valid dates, leave type and session"
        )
    if date.fromisoformat(decision.date_from) > date.fromisoformat(decision.date_to):
        raise HRFailure("validation_failed", "Invalid leave interval")
    try:
        days = Decimal(decision.requested_days)
    except (TypeError, InvalidOperation) as exc:
        raise HRFailure("validation_failed", "Invalid requested days") from exc
    if not days.is_finite() or days < 0 or days % Decimal("0.5"):
        raise HRFailure(
            "validation_failed",
            "Requested days must be a non-negative half-day multiple",
        )
    if not decision.evidence_refs or not decision.policy_version:
        raise HRFailure(
            "validation_failed", "A proposal needs verifiable policy and data evidence"
        )
    return decision.model_dump()


def skill_matches(message):
    text = message.casefold()
    return any(term in text for term in ["nghỉ phép", "nghỉ không lương", "phép năm"])
