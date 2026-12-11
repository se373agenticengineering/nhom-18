"""Allowlisted HR tool registry with timeout, error mapping and policy checks."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError

from pydantic import ValidationError

from .schemas import HRFailure


class HRTools:
    def __init__(self, repository, trace=None, timeout=10.0, max_retries=2):
        if timeout <= 0 or not 0 <= max_retries <= 2:
            raise ValueError("Invalid timeout/retry policy")
        self.repository = repository
        self.trace = trace
        self.timeout = timeout
        self.max_retries = max_retries
        self.handlers = {
            name: getattr(self, name)
            for name in [
                "get_employee",
                "get_leave_balance",
                "get_shift_schedule",
                "get_attendance",
                "update_leave",
                "list_employees",
                "create_employee",
                "decide_employee_request",
            ]
        }

    def call(self, name, identity, run_id="run_tool", **kwargs):
        name = name.removeprefix("hr_mcp.")
        failure = None
        recorded_failure = False
        try:
            self.repository.verify_identity(identity)
            if name not in self.handlers:
                raise HRFailure("policy_denied", "Tool is outside the HR allowlist")
            writes = ("update_leave", "create_employee", "decide_employee_request")
            for attempt in range((self.max_retries if name not in writes else 0) + 1):
                try:
                    if name in writes:
                        # SQLite's bounded transaction runs synchronously: a timed-out
                        # background writer must never commit after reporting failure.
                        result = self.handlers[name](identity, **kwargs)
                    else:
                        pool = ThreadPoolExecutor(max_workers=1)
                        future = pool.submit(self.handlers[name], identity, **kwargs)
                        try:
                            result = future.result(timeout=self.timeout)
                        finally:
                            pool.shutdown(wait=False, cancel_futures=True)
                    self._record(run_id, name, identity, kwargs, result, "allow")
                    return result
                except TimeoutError:
                    failure = HRFailure("tool_timeout", "HR tool timed out", True)
                except HRFailure as exc:
                    failure = exc
                except sqlite3.OperationalError as exc:
                    failure = HRFailure(
                        "tool_error",
                        "HR database temporarily unavailable",
                        "locked" in str(exc).lower(),
                    )
                except (TypeError, ValueError, ValidationError):
                    failure = HRFailure("validation_failed", "Invalid HR tool arguments")
                except Exception:  # noqa: BLE001 - external tool boundary returns a safe error
                    failure = HRFailure("tool_error", "HR service failed; no data was inferred")
                if failure is not None:
                    self._record(
                        run_id,
                        name,
                        identity,
                        kwargs | {"attempt": attempt + 1},
                        {"error": failure.info.model_dump()},
                        "deny" if failure.info.code == "policy_denied" else "error",
                    )
                    recorded_failure = True
                if failure is None or not failure.info.retryable or attempt == self.max_retries:
                    break
        except HRFailure as exc:
            failure = exc
        except (ValidationError, TypeError, ValueError):
            failure = HRFailure("policy_denied", "Invalid identity")
        except Exception:  # noqa: BLE001 - identity lookup is also an external boundary
            failure = HRFailure("tool_error", "HR service unavailable; no data was inferred")
        failure = failure or HRFailure("internal", "Unexpected HR tool failure")
        result = {"error": failure.info.model_dump()}
        if not recorded_failure:
            self._record(
                run_id,
                name,
                identity,
                kwargs,
                result,
                "deny" if failure.info.code == "policy_denied" else "error",
            )
        return result

    def _record(self, run_id, name, identity, inputs, result, decision):
        if self.trace:
            self.trace.event(run_id, "tool", name, identity, input=inputs, output=result)
            self.trace.audit(
                run_id,
                identity,
                name,
                decision,
                result.get("error", {}).get("code", "ok"),
            )

    def get_employee(self, identity, employee_id):
        self.repository.authorize_employee(identity, employee_id)
        return self.repository.employee(employee_id)

    def get_leave_balance(self, identity, employee_id, year):
        self.repository.authorize_employee(identity, employee_id)
        if isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 2200:
            raise HRFailure("validation_failed", "Invalid balance year")
        return self.repository.balances(employee_id, year)

    def get_shift_schedule(self, identity, branch, date_from, date_to, employee_id=None):
        who = self.repository.authorize_branch(identity, branch)
        if employee_id:
            self.repository.authorize_employee(identity, employee_id)
        if who["role"] == "staff":
            employee_id = who["user_id"]
        return {"shifts": self.repository.shifts(branch, date_from, date_to, employee_id)}

    def get_attendance(self, identity, branch, date_from, date_to, employee_id=None):
        who = self.repository.authorize_branch(identity, branch)
        if employee_id:
            self.repository.authorize_employee(identity, employee_id)
        if who["role"] == "staff":
            employee_id = who["user_id"]
        return self.repository.attendance(branch, date_from, date_to, employee_id)

    def update_leave(self, identity, approval_id):
        return self.repository.apply_leave(approval_id, identity)

    def list_employees(self, identity, branch=None):
        return self.repository.list_employees(identity, branch)

    def create_employee(self, identity, full_name, department, role, branch, joined_date=None, manager_id=None):
        return self.repository.create_employee(identity, full_name, department, role, branch, joined_date, manager_id)

    def decide_employee_request(self, identity, request_id, decision, note=""):
        return self.repository.decide_employee_request(identity, request_id, decision, note)
