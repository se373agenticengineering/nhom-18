"""Agent loop (#86) chạy với module thật: `ToolRegistry` (#17) và `FakeLLMClient` (#14)."""

from __future__ import annotations

from opsagent.core.llm import FakeLLMClient
from opsagent.core.loop import AgentLoop, LoopConfig
from opsagent.core.schemas import Identity, ToolCall
from opsagent.core.stop import StopReason
from opsagent.core.tools import ToolRegistry

WHO = Identity(user_id="emp_017", department="hr", role="staff", branch="q1", channel="web", channel_user_id="web-1")


def make_registry() -> tuple[ToolRegistry, list[tuple[Identity, str, int]]]:
    registry = ToolRegistry()
    seen: list[tuple[Identity, str, int]] = []

    @registry.register(
        name="hr_mcp.get_leave_balance", description="Read remaining leave days of an employee for a year."
    )
    def get_leave_balance(identity: Identity, employee_id: str, year: int) -> dict:
        seen.append((identity, employee_id, year))
        return {"employee_id": employee_id, "year": year, "remaining_days": 7}

    return registry, seen


def call(name: str, args: dict, i: int = 0) -> dict:
    return {"tool_calls": [ToolCall(id=f"call_{i}", name=name, args=args)]}


def test_loop_runs_with_real_registry_and_llm_client():
    registry, seen = make_registry()
    llm = FakeLLMClient(
        responses=[
            call("hr_mcp.get_leave_balance", {"employee_id": "emp_017", "year": "2026"}),
            {"content": "emp_017 còn 7 ngày phép năm 2026."},
        ]
    )
    cfg = LoopConfig(agent="hr", dept="hr", allowed_tools=frozenset({"hr_mcp.get_leave_balance"}))
    res = AgentLoop(llm, registry, cfg).run("emp_017 còn mấy ngày phép năm 2026?", identity=WHO)

    assert res.stop_reason is StopReason.DONE
    # registry thật nhận identity do harness gắn và ép kiểu args ("2026" → 2026)
    assert seen == [(WHO, "emp_017", 2026)]
    # schema tool lấy từ registry thật, không lộ tham số identity
    tools = llm.calls[0]["tools"]
    assert [t["name"] for t in tools] == ["hr_mcp.get_leave_balance"]
    assert "identity" not in tools[0]["parameters"].get("properties", {})
    assert res.usage.tokens_in == 200 and res.usage.tokens_out == 100


def test_invalid_args_from_real_registry_go_back_to_model():
    registry, seen = make_registry()
    llm = FakeLLMClient(
        responses=[
            call("hr_mcp.get_leave_balance", {"employee_id": "emp_017", "year": "năm nay"}),
            call("hr_mcp.get_leave_balance", {"employee_id": "emp_017", "year": 2026}, i=1),
            {"content": "Còn 7 ngày."},
        ]
    )
    cfg = LoopConfig(agent="hr", dept="hr", allowed_tools=frozenset({"hr_mcp.get_leave_balance"}))
    res = AgentLoop(llm, registry, cfg).run("emp_017 còn mấy ngày phép?", identity=WHO)

    assert res.stop_reason is StopReason.DONE
    assert len(seen) == 1
    first_tool_msg = next(m for m in llm.calls[1]["messages"] if m.role == "tool")
    assert '"status":"invalid_param"' in first_tool_msg.content
