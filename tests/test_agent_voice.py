"""Agent tự diễn đạt lỗi (`OrchestratorAgent.explain`) và tiến độ trực tiếp của `AgentLoop`."""

from opsagent.assistant.orchestrator import OrchestratorAgent
from opsagent.core.llm import FakeLLMClient
from opsagent.core.loop import _progress_title
from opsagent.service import BusTracer, EventBus

FALLBACK = "Việc kho bị lỗi."


def _explain(reply: str, **kwargs) -> str:
    agent = OrchestratorAgent(FakeLLMClient(responses=[reply]), {})
    return agent.explain("tra kho", "Kho bị lỗi, phiếu apr_1.", FALLBACK, **kwargs)


def test_explain_uses_model_reply_when_grounded():
    reply = "Mình chưa tra được kho, bạn thử lại sau nhé."
    assert _explain(reply) == reply


def test_explain_falls_back_on_invented_number_missing_code_or_non_vietnamese():
    assert _explain("Kho còn 500 thùng.") == FALLBACK
    assert _explain("Mình chưa tra được kho.", required=("apr_1",)) == FALLBACK
    assert _explain("{}") == FALLBACK


def test_bus_tracer_progress_is_published_as_own_event():
    bus = EventBus()
    bus.open("run_1")
    BusTracer(bus, "run_1").progress(progress="k", title="Đang suy nghĩ", status="running")
    [event] = bus.history("run_1")
    assert event.type == "progress" and event.data["progress"] == "k"


def test_progress_title_names_agent_and_task():
    args = {"subtasks": [{"department": "ops", "action": "get_stock"}]}
    assert _progress_title("orchestrator", "delegate", args) == "Agent Vận hành - Kiểm tra tồn kho"
    assert _progress_title("ops", "inventory_mcp.list_stock", {}) == "Agent Vận hành - Xem tồn kho"
    assert _progress_title("orchestrator", "delegate", {"subtasks": "hỏng"}) == "Giao việc cho phòng ban"
