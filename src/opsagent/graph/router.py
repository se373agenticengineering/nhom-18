"""Graph LangGraph định tuyến của UC-01 (spec UC-01 §3).

classify → validate ─┬─ sai, còn lượt sửa → classify
                     ├─ sai, hết lượt / lỗi LLM → report_error
                     └─ ok → single | multi | sop | ask_user | reject

Các nút phụ thuộc phần khác được truyền vào từ ngoài để graph chạy được trước khi chúng xong:
agent phòng ban (`agents`), hỏi đáp SOP (UC-02, `sop_handler`), dispatch DAG (#26, `multi_handler`)
và kiểm quyền tầng 1 (UC-09, `policy_check`).
"""

from __future__ import annotations

from collections.abc import Callable

from langgraph.graph import END, START, StateGraph

from opsagent.core.llm import BaseLLMClient
from opsagent.core.schemas import (
    ErrorInfo,
    Identity,
    OpsRequest,
    OpsState,
    Subtask,
    SubtaskResult,
)
from opsagent.graph.catalog import Catalog, load_catalog
from opsagent.graph.classify import classify
from opsagent.graph.validate import validate_request

MAX_CORRECTIONS = 2

AgentHandler = Callable[[Subtask, Identity], SubtaskResult]
# (identity, department, action) -> (được phép?, lý do)
PolicyCheck = Callable[[Identity, str, str], tuple[bool, str]]
SopHandler = Callable[[str, Identity], str]
MultiHandler = Callable[[OpsRequest, Identity], dict]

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
}


class RouterState(OpsState, total=False):
    feedback: list[str]  # lỗi của lượt classify gần nhất, đưa lại cho model
    llm_failed: bool  # lỗi gọi LLM (timeout, mạng): không tự sửa
    retry: bool  # validate sai và còn lượt sửa


def allow_all(identity: Identity, department: str, action: str) -> tuple[bool, str]:
    return True, "no policy configured"


def _ask_question(missing: list[str]) -> str:
    items = ", ".join(MISSING_LABELS.get(m, m.replace("_", " ")) for m in missing)
    return f"Mình cần thêm thông tin để xử lý yêu cầu: {items}. Bạn bổ sung giúp mình nhé?"


def build_router(
    llm: BaseLLMClient,
    agents: dict[str, AgentHandler],
    *,
    catalog: Catalog | None = None,
    policy_check: PolicyCheck = allow_all,
    sop_handler: SopHandler | None = None,
    multi_handler: MultiHandler | None = None,
    checkpointer=None,
):
    cat = catalog if catalog is not None else load_catalog()

    def classify_node(state: RouterState) -> dict:
        out = classify(llm, state["message"], state["identity"], cat, state.get("feedback") or [])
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
        return state["request"].route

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
        return {"final_answer": "Yêu cầu này nằm ngoài phạm vi trợ lý vận hành nên mình không xử lý được."}

    def ask_user_node(state: RouterState) -> dict:
        return {"final_answer": _ask_question(state["request"].missing_info)}

    def sop_node(state: RouterState) -> dict:
        if sop_handler is None:
            return {"final_answer": "Phần hỏi đáp quy định nội bộ chưa sẵn sàng."}
        return {"final_answer": sop_handler(state["message"], state["identity"])}

    def single_node(state: RouterState) -> dict:
        task = state["request"].subtasks[0]
        identity = state["identity"]
        allowed, reason = policy_check(identity, task.department, task.action)
        if not allowed:
            res = SubtaskResult(
                subtask_id=task.id,
                department=task.department,
                status="failed",
                summary="Bạn không có quyền thực hiện yêu cầu này.",
                error=ErrorInfo(code="policy_denied", message=reason, retryable=False),
            )
        elif task.department not in agents:
            res = SubtaskResult(
                subtask_id=task.id,
                department=task.department,
                status="failed",
                summary=f"Agent phòng {task.department} chưa sẵn sàng.",
                error=ErrorInfo(
                    code="internal",
                    message=f"no agent for {task.department}",
                    retryable=False,
                ),
            )
        else:
            res = agents[task.department](task, identity)
        update: dict = {"results": {task.id: res}, "final_answer": res.summary}
        if res.approval_id:
            update["pending_approvals"] = [
                *state.get("pending_approvals", []),
                res.approval_id,
            ]
        return update

    def multi_node(state: RouterState) -> dict:
        if multi_handler is None:
            return {"final_answer": "Yêu cầu liên phòng ban chưa được hỗ trợ ở phiên bản này."}
        return multi_handler(state["request"], state["identity"])

    g = StateGraph(RouterState)
    g.add_node("classify", classify_node)
    g.add_node("validate", validate_node)
    g.add_node("report_error", report_error_node)
    g.add_node("reject", reject_node)
    g.add_node("ask_user", ask_user_node)
    g.add_node("sop", sop_node)
    g.add_node("single", single_node)
    g.add_node("multi", multi_node)
    g.add_edge(START, "classify")
    g.add_edge("classify", "validate")
    g.add_conditional_edges(
        "validate",
        after_validate,
        ["classify", "report_error", "reject", "ask_user", "sop", "single", "multi"],
    )
    for node in ("report_error", "reject", "ask_user", "sop", "single", "multi"):
        g.add_edge(node, END)
    return g.compile(checkpointer=checkpointer)
