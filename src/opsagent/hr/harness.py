"""HR adapters for the shared AgentLoop and ToolRegistry.

Offline mode makes deterministic tool proposals; it does not pretend to be an LLM.
Injected extraction clients use the same loop and bounded schema repair lifecycle.
Repository authorization remains the final authority for all employee scopes.
"""

from inspect import signature
from pathlib import Path
from uuid import uuid4

import yaml

from opsagent.core.loop import AgentLoop, LoopConfig
from opsagent.core.schemas import LLMResponse, ToolCall, Usage
from opsagent.core.stop import Budget, StopReason
from opsagent.core.tools import ToolRegistry
from opsagent.policy.hooks import registry_policy_hook

from .schemas import Identity

ROOT = Path(__file__).resolve().parents[3]


def config(system_prompt=""):
    metadata = yaml.safe_load((ROOT / "agents/hr/agent.yaml").read_text(encoding="utf-8"))
    return LoopConfig(
        agent="hr",
        dept="hr",
        system_prompt=system_prompt,
        allowed_tools=frozenset(metadata["tools"]),
        approval_tools=frozenset(metadata["approval_tools"]),
        budget=Budget(max_steps=8),
        max_answer_fixes=2,
    )


def registry_for(tools, run_id):
    # Tầng 2 UC-09: kiểm quyền người dùng gốc trước handler. Không ghi audit ở hook vì
    # HRTools (thành công) và record_registry_failure (bị chặn) đã ghi đúng 1 dòng.
    registry = ToolRegistry(agents_dir=ROOT / "agents", policy_hook=registry_policy_hook(run_id, write_audit=False))

    def invoke(name, identity, **kwargs):
        return tools.call(name, identity, run_id=run_id, **kwargs)

    def get_employee(identity: Identity, employee_id: str):
        return invoke("get_employee", identity, employee_id=employee_id)

    def get_leave_balance(identity: Identity, employee_id: str, year: int):
        return invoke("get_leave_balance", identity, employee_id=employee_id, year=year)

    def get_shift_schedule(
        identity: Identity, branch: str, date_from: str, date_to: str, employee_id: str | None = None
    ):
        return invoke(
            "get_shift_schedule", identity, branch=branch, date_from=date_from, date_to=date_to, employee_id=employee_id
        )

    def get_attendance(identity: Identity, branch: str, date_from: str, date_to: str, employee_id: str | None = None):
        return invoke(
            "get_attendance", identity, branch=branch, date_from=date_from, date_to=date_to, employee_id=employee_id
        )

    def update_leave(identity: Identity, approval_id: str):
        return invoke("update_leave", identity, approval_id=approval_id)

    for handler in (get_employee, get_leave_balance, get_shift_schedule, get_attendance, update_leave):
        registry.register(
            handler,
            name="hr_mcp." + handler.__name__,
            side_effect=handler is update_leave,
            max_retries=0,
            timeout=tools.timeout * (tools.max_retries + 1) + 1,
        )

    def record_registry_failure(record):
        # Successful handlers already record through HRTools. Registry rejections
        # never reach those handlers, so preserve their audit evidence here.
        if tools.trace and record["status"] not in {"ok", "no_data"}:
            who = {"user_id": record["user_id"]}
            tools.trace.event(run_id, "policy", "registry_result", who, output=record)
            tools.trace.audit(run_id, who, record["tool"], "deny", record["status"])

    registry.audit_hook = record_registry_failure
    return registry


class PlannedToolClient:
    """Single deterministic proposal for a machine-controlled HR workflow step."""

    def __init__(self, name, args):
        self.name, self.args, self.called = name, args, False

    def generate(self, messages, tools=None):
        if not self.called:
            self.called = True
            return LLMResponse(tool_calls=[ToolCall(id=uuid4().hex, name=self.name, args=self.args)])
        return LLMResponse(content="completed")


def call_tool(tools, name, identity, run_id, kwargs):
    registry = registry_for(tools, run_id)
    data = []

    def complete(state, answer):
        if state.observations:
            observation = state.observations[-1]
            data.append(observation.result)
            return True
        return "No tool observation was received."

    loop = AgentLoop(
        PlannedToolClient("hr_mcp." + name, kwargs),
        registry,
        config(),
        done=complete,
        tracer=tools.trace.tracer(run_id, identity) if tools.trace else None,
    )
    result = loop.run("Execute the prescribed HR lookup.", identity=Identity.model_validate(identity), run_id=run_id)
    if result.stop_reason != StopReason.DONE or not data:
        return {
            "error": {
                "code": "policy_denied" if result.stop_reason == StopReason.NEEDS_HUMAN else "tool_error",
                "message": "HR harness stopped safely: " + result.stop_reason.value,
                "retryable": False,
            }
        }
    observation = data[-1]
    if observation.status not in {"ok", "no_data"}:
        return {"error": observation.error.model_dump()}
    return observation.data


class ExtractionClient:
    """Translate legacy injected parsers and shared clients without double-calling.

    The model's JSON is an intermediate extraction, validated by the completion
    callback. Only a fixed marker is a loop answer; it is never the business reply.
    """

    def __init__(self, client):
        self.client = client
        self.candidate = None

    def generate(self, messages, tools=None):
        params = signature(self.client.generate).parameters
        if "response_format" in params:
            payload = messages if "tools" in params else [message.model_dump(exclude_none=True) for message in messages]
            response = self.client.generate(
                payload,
                temperature=0,
                response_format={"type": "json_object"},
            )
        elif "tools" in params:
            response = self.client.generate(messages, tools=tools)
        else:
            response = self.client.generate([message.model_dump(exclude_none=True) for message in messages])
        self.candidate = response.content
        usage = getattr(response, "usage", None)
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump()
        usage = usage if isinstance(usage, dict) else {}
        usage = Usage(
            tokens_in=usage.get("tokens_in", usage.get("input_tokens", 0)),
            tokens_out=usage.get("tokens_out", usage.get("output_tokens", 0)),
            cached_tokens=usage.get("cached_tokens", 0),
            cost_usd=usage.get("cost_usd", 0),
        )
        calls = getattr(response, "tool_calls", []) or []
        return LLMResponse(content="extracted", tool_calls=calls, usage=usage)
