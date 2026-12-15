"""Graph LangGraph định tuyến của UC-01 (spec UC-01 §3).

classify → validate ─┬─ sai, còn lượt sửa → classify
                     ├─ sai, hết lượt / lỗi LLM → report_error
                     └─ ok → sop | ask_user | reject
                             └ single | multi → policy_check_dispatch → dispatch ⇄ run_subtask → aggregate

Dispatch DAG nằm ở `graph/dispatch.py`. Lý do: docs/design-notes.md "Định tuyến yêu cầu".
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import (
    ErrorInfo,
    Identity,
    OpsRequest,
    OpsState,
)
from opsagent.core.trace import Tracer
from opsagent.graph.catalog import Catalog, load_catalog
from opsagent.graph.classify import classify
from opsagent.graph.dispatch import AgentHandler, PolicyCheck, build_dispatch_nodes
from opsagent.graph.validate import validate_request
from opsagent.policy.hooks import DispatchPolicy

MAX_CORRECTIONS = 2

SopHandler = Callable[[str, Identity], str]
RejectHandler = Callable[[str, Identity, OpsRequest], str]
OptionLookup = Callable[[str, Identity], list[str]]

# Nhãn tiếng Việt cho khoá missing_info; khoá lạ thì giữ nguyên
MISSING_LABELS = {
    "supplier": "nhà cung cấp",
    "quantity": "số lượng",
    "branch": "chi nhánh",
    "sku": "mặt hàng",
    "date_range": "khoảng thời gian",
    "date": "ngày",
    "employee": "nhân viên",
    "amount": "số tiền",
    "incident": "sự việc cụ thể",
    "report_type": "loại báo cáo",
    "invoice": "hoá đơn",
    "customer": "khách hàng",
}


class RouterState(OpsState, total=False):
    feedback: list[str]  # lỗi của lượt classify gần nhất, đưa lại cho model
    history: list[dict[str, str]]  # cửa sổ hội thoại các lượt trước (nếu có)
    context_summary: str  # tóm tắt nén các lượt cũ hơn trong cùng thread
    llm_failed: bool  # lỗi gọi LLM (timeout, mạng): không tự sửa
    retry: bool  # validate sai và còn lượt sửa
    # do policy_check_dispatch ghi, dùng cho span `dispatch` và giới hạn 3 phút
    dispatch_span_id: str
    dispatch_ts: str
    dispatch_started: float
    dispatch_layers: list[list[str]]


def allow_all(identity: Identity, department: str, action: str) -> tuple[bool, str]:
    """Chỉ dùng trong test cần bỏ qua UC-09; đường chạy chính mặc định kiểm bằng `DispatchPolicy`."""
    return True, "no policy configured"


def _ask_question(missing: list[str], suggestions: dict[str, list[str]] | None = None) -> str:
    items = ", ".join(MISSING_LABELS.get(m, m.replace("_", " ")) for m in missing)
    question = f"Mình cần thêm thông tin để xử lý yêu cầu: {items}. Bạn bổ sung giúp mình nhé?"
    if not suggestions:
        return question
    hints: list[str] = []
    for key, opts in suggestions.items():
        clean = [str(o).strip() for o in opts if str(o).strip()][:5]
        if clean:
            label = MISSING_LABELS.get(key, key.replace("_", " "))
            hints.append(f"Gợi ý {label}: {', '.join(clean)}")
    if not hints:
        return question
    return question + "\n" + "\n".join(hints)


def build_router(
    llm: BaseLLMClient,
    agents: dict[str, AgentHandler],
    *,
    catalog: Catalog | None = None,
    policy_check: PolicyCheck | None = None,
    sop_handler: SopHandler | None = None,
    reject_handler: RejectHandler | None = None,
    option_lookup: OptionLookup | None = None,
    tracer: Tracer | None = None,
    checkpointer=None,
    **dispatch_opts: Any,
):
    """`dispatch_opts`: `subtask_timeout_s`, `run_timeout_s` (mặc định 60 giây và 3 phút)."""
    cat = catalog if catalog is not None else load_catalog()
    check = policy_check if policy_check is not None else DispatchPolicy()
    nodes = build_dispatch_nodes(agents, check, tracer, **dispatch_opts)

    def classify_node(state: RouterState) -> dict:
        out = classify(
            llm,
            state["message"],
            state["identity"],
            cat,
            state.get("feedback") or [],
            history=state.get("history"),
            context_summary=state.get("context_summary") or "",
        )
        if out.llm_error is not None:
            return {"request": None, "llm_failed": True, "errors": [out.llm_error]}
        return {
            "request": out.request,
            "feedback": [out.error] if out.error else [],
            "llm_failed": False,
        }

    def validate_node(state: RouterState) -> dict:
        if state.get("llm_failed"):
            return {}
        req = state.get("request")
        feedback = list(state.get("feedback") or []) if req is None else validate_request(req, cat)
        if not feedback:
            return {"feedback": []}
        retries = state.get("llm_retries", 0)
        if retries < MAX_CORRECTIONS:
            return {"feedback": feedback, "retry": True, "llm_retries": retries + 1}
        return {"feedback": feedback, "retry": False}

    def after_validate(state: RouterState) -> str:
        if state.get("llm_failed"):
            return "report_error"
        if state.get("feedback"):
            return "classify" if state.get("retry") else "report_error"
        route = state["request"].route
        return "policy_check_dispatch" if route in ("single", "multi") else route

    def report_error_node(state: RouterState) -> dict:
        if state.get("llm_failed"):
            msg = "Hệ thống đang gặp sự cố khi đọc yêu cầu. Bạn thử lại sau ít phút nhé."
            return {"final_answer": msg}
        err = ErrorInfo(
            code="validation_failed",
            message="; ".join(state.get("feedback") or []) or "invalid OpsRequest",
            retryable=False,
        )
        msg = "Mình chưa hiểu được yêu cầu này. Bạn diễn đạt lại cụ thể hơn (việc cần làm, chi nhánh, mặt hàng) nhé?"
        return {"request": None, "final_answer": msg, "errors": [err]}

    def reject_node(state: RouterState) -> dict:
        if reject_handler is not None:
            return {"final_answer": reject_handler(state["message"], state["identity"], state["request"])}
        return {
            "final_answer": (
                "Yêu cầu này nằm ngoài phạm vi trợ lý vận hành (hoặc liên quan đến giao dịch chuyển tiền trực tiếp) "
                "nên mình không xử lý được. Mình có thể hỗ trợ các việc nội bộ như tra cứu lịch ca, nghỉ phép, "
                "tồn kho, doanh thu, đối chiếu hoá đơn, lập lịch báo cáo và hỏi đáp quy định công ty."
            )
        }

    def ask_user_node(state: RouterState) -> dict:
        missing = list(state["request"].missing_info)
        context = str(state.get("context_summary") or "")
        if "Active pending write draft; resolve short follow-ups against this form." in context:
            return {"final_answer": "Hãy bổ sung thông tin còn thiếu cho bản nháp đang mở, hoặc yêu cầu hủy bản nháp."}
        suggestions: dict[str, list[str]] = {}
        if option_lookup is not None:
            for key in missing:
                if key in {"supplier", "sku", "branch"}:
                    try:
                        opts = option_lookup(key, state["identity"])
                    except Exception:  # noqa: BLE001
                        opts = []
                    if opts:
                        suggestions[key] = list(opts)[:5]
        return {"final_answer": _ask_question(missing, suggestions)}

    def sop_node(state: RouterState) -> dict:
        if sop_handler is None:
            return {"final_answer": "Phần hỏi đáp quy định nội bộ chưa sẵn sàng."}
        return {"final_answer": sop_handler(state["message"], state["identity"])}

    g = StateGraph(RouterState)
    g.add_node("classify", classify_node)
    g.add_node("validate", validate_node)
    g.add_node("report_error", report_error_node)
    g.add_node("reject", reject_node)
    g.add_node("ask_user", ask_user_node)
    g.add_node("sop", sop_node)
    for name in ("policy_check_dispatch", "dispatch", "run_subtask", "aggregate"):
        g.add_node(name, nodes[name])
    g.add_edge(START, "classify")
    g.add_edge("classify", "validate")
    g.add_conditional_edges(
        "validate",
        after_validate,
        ["classify", "report_error", "reject", "ask_user", "sop", "policy_check_dispatch"],
    )
    g.add_edge("policy_check_dispatch", "dispatch")
    g.add_conditional_edges("dispatch", nodes["after_dispatch"], ["run_subtask", "aggregate"])
    g.add_edge("run_subtask", "dispatch")
    for node in ("report_error", "reject", "ask_user", "sop", "aggregate"):
        g.add_edge(node, END)
    return g.compile(checkpointer=checkpointer)
