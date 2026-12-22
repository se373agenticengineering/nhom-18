"""Persistent LangGraph HR workflow with explicit human approval boundaries."""

from __future__ import annotations

from pathlib import Path
from threading import RLock
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from opsagent.core.checkpointer import open_checkpointer
from opsagent.mcp.hr_mcp import HRMCPClient

from .agent import HRAgent, _identity
from .repository import HRRepository
from .schemas import HRFailure
from .tools import HRTools
from .trace import Trace


class HRState(TypedDict, total=False):
    run_id: str
    identity: dict
    message: str
    submitted_at: str
    request_approval: bool
    form: dict
    decision: dict
    approval_id: str
    resume_payload: dict
    result: dict
    retry_apply: bool


class HRWorkflow:
    def __init__(
        self,
        data_dir="var/uc03",
        fixture_dir="data/hr",
        llm=None,
        mcp_transport=None,
        include_full_skill=False,
        *,
        company_db=None,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repository = HRRepository(self.data_dir / "hr.db", fixture_dir, company_db=company_db)
        self.repository.seed()
        self.trace = Trace(self.data_dir / "traces")
        # Agent HR gọi tool qua hr_mcp; HRTools chỉ chạy phía server (kiểm policy tầng 2).
        self.tools = HRMCPClient(
            self.data_dir,
            fixture_dir,
            self.trace,
            transport=mcp_transport,
            server_tools=HRTools(self.repository, self.trace),
            repository=self.repository,
        )
        self.agent = HRAgent(self.tools, llm=llm, include_full_skill=include_full_skill)
        saver, self._connection = open_checkpointer(self.data_dir / "checkpoints.db")
        self._lock = RLock()
        builder = StateGraph(HRState)
        builder.add_node("review", self._review_node)
        builder.add_node("create_approval", self._create_node)
        builder.add_node("await_manager", self._await_node)
        builder.add_node("apply_decision", self._apply_node)
        builder.add_conditional_edges(
            START,
            lambda state: "retry" if state.get("retry_apply") else "review",
            {"review": "review", "retry": "apply_decision"},
        )
        builder.add_conditional_edges("review", self._route, {"approval": "create_approval", "end": END})
        builder.add_edge("create_approval", "await_manager")
        builder.add_edge("await_manager", "apply_decision")
        builder.add_edge("apply_decision", END)
        self.graph = builder.compile(checkpointer=saver)

    @staticmethod
    def _config(run_id):
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 10}

    @staticmethod
    def _result(run_id, output=None, status="done", approval_id=None, error=None):
        return {
            "run_id": run_id,
            "status": status,
            "output": output or {},
            "approval_id": approval_id,
            "error": error,
        }

    def _review_node(self, state):
        decision = self.agent.review(
            state["identity"], state["message"], state["submitted_at"], state["run_id"], form=state.get("form")
        )
        result = self._result(
            state["run_id"],
            decision,
            "failed" if decision.get("error") else "done",
            error=decision.get("error"),
        )
        return {"decision": decision, "result": result}

    @staticmethod
    def _route(state):
        return (
            "approval"
            if state["request_approval"]
            and not state["decision"].get("error")
            # Đơn needs_info hoặc recommend_reject không đủ điều kiện nên không tạo phiếu chờ duyệt.
            and state["decision"]["recommendation"] == "recommend_approve"
            else "end"
        )

    def _create_node(self, state):
        approval = self.repository.create_approval(state["run_id"], state["identity"], state["decision"])
        self.trace.event(
            state["run_id"],
            "approval",
            "request_approval",
            identity=state["identity"],
            output={
                "approval_id": approval["approval_id"],
                "status": approval["status"],
            },
        )
        self.trace.audit(
            state["run_id"],
            state["identity"],
            "request_approval",
            "allow",
            "pending_approval",
            resource="hr.approval",
            action="create",
            approval_id=approval["approval_id"],
        )
        return {
            "approval_id": approval["approval_id"],
            "result": self._result(
                state["run_id"],
                state["decision"],
                "waiting_approval",
                approval["approval_id"],
            ),
        }

    def _await_node(self, state):
        self.trace.event(
            state["run_id"],
            "approval",
            "interrupt_checkpoint",
            identity=state["identity"],
            output={"approval_id": state["approval_id"]},
        )
        self.trace.audit(
            state["run_id"],
            state["identity"],
            "interrupt_checkpoint",
            "allow",
            "waiting_approval",
            resource="hr.approval",
            action="wait",
            approval_id=state["approval_id"],
        )
        payload = interrupt({"approval_id": state["approval_id"], "run_id": state["run_id"]})
        approval = self.repository.get_approval(state["approval_id"])
        if payload.get("approval_id") != approval["approval_id"] or payload.get("run_id") != approval["run_id"]:
            raise HRFailure("validation_failed", "Resume does not match the waiting approval")
        # The graph repeats authorization after interrupt; the original requester
        # identity remains unchanged in state and is never replaced by the manager.
        self.repository.decide_approval(
            approval["approval_id"],
            payload["identity"],
            payload["decision"],
            payload.get("note", ""),
        )
        self.trace.event(
            state["run_id"],
            "approval",
            "resume_revalidate",
            identity=payload["identity"],
            output={
                "approval_id": approval["approval_id"],
                "decision": payload["decision"],
            },
        )
        self.trace.audit(
            state["run_id"],
            payload["identity"],
            "resume_revalidate",
            "allow",
            payload["decision"],
            resource="hr.approval",
            action="resume",
            approval_id=approval["approval_id"],
        )
        return {"resume_payload": payload}

    def _apply_node(self, state):
        approval = self.repository.get_approval(state["approval_id"])
        output = dict(state["decision"], approval_status=approval["status"])
        if approval["status"] == "approved":
            update = self.tools.call(
                "update_leave",
                state["identity"],
                approval_id=state["approval_id"],
                run_id=state["run_id"],
            )
            output["update_result"] = update
            if update.get("error"):
                return {
                    "result": self._result(
                        state["run_id"],
                        output,
                        "failed",
                        state["approval_id"],
                        update["error"],
                    )
                }
        else:
            output["update_result"] = {"applied": False, "already_applied": False}
        self.trace.event(
            state["run_id"],
            "node",
            "notify_result",
            identity=state["identity"],
            output={
                "approval_status": approval["status"],
                "applied": output["update_result"].get("applied", False),
            },
        )
        return {"result": self._result(state["run_id"], output, "done", state["approval_id"])}

    def review(self, identity, message, submitted_at, run_id=None, request_approval=False, form=None):
        run_id = run_id or "run_" + uuid4().hex
        identity = _identity(identity)
        with self._lock:
            try:
                # Existing run IDs are immutable; no replacing another request.
                previous = self.graph.get_state(self._config(run_id))
                if previous.values:
                    if (
                        previous.values.get("identity") != identity
                        or previous.values.get("message") != message
                        or previous.values.get("submitted_at") != submitted_at
                        or previous.values.get("request_approval") != request_approval
                        or previous.values.get("form", {}) != (form or {})
                    ):
                        raise HRFailure(
                            "validation_failed",
                            "Run ID already belongs to another request",
                        )
                    return previous.values["result"]
                state = self.graph.invoke(
                    {
                        "run_id": run_id,
                        "identity": identity,
                        "message": message,
                        "submitted_at": submitted_at,
                        "request_approval": request_approval,
                        "form": form or {},
                        "retry_apply": False,
                    },
                    self._config(run_id),
                )
                return state["result"]
            except HRFailure as exc:
                return self._failure(run_id, exc, identity=identity)

    def resume(self, identity, approval_id, decision, note=""):
        identity = _identity(identity)
        run_id = None
        with self._lock:
            try:
                if self.repository.has_employee_request(approval_id):
                    run_id = approval_id
                    res = self.repository.decide_employee_request(identity, approval_id, decision, note)
                    self.trace.audit(
                        run_id,
                        identity,
                        "decide_employee_request",
                        "allow",
                        decision,
                        resource="hr.employee_request",
                        action="decide",
                        approval_id=approval_id,
                    )
                    return {"status": res.get("status", decision), "approval_id": approval_id, "output": res}
                approval = self.repository.get_approval(approval_id)
                run_id = approval["run_id"]
                # Gateway boundary authorization before changing graph state.
                self.repository.decide_approval(approval_id, identity, decision, note)
                self.trace.audit(
                    run_id,
                    identity,
                    "decide_approval",
                    "allow",
                    decision,
                    resource="hr.approval",
                    action="decide",
                    approval_id=approval_id,
                )
                config = self._config(run_id)
                state = self.graph.get_state(config)
                if not state.values or state.values.get("approval_id") != approval_id:
                    raise HRFailure("validation_failed", "No checkpoint matches this approval")
                if not state.next:
                    previous = state.values["result"]
                    # A failed write can be retried explicitly using the same
                    # approved immutable payload. Re-enter only the apply node,
                    # not extraction or approval creation. Repository transaction
                    # and unique keys make a committed-but-lost response safe.
                    if (
                        approval["status"] == "approved"
                        and previous["status"] == "failed"
                        and (previous.get("error") or {}).get("retryable")
                    ):
                        retried = self.graph.invoke({"retry_apply": True}, config)
                        return retried["result"]
                    return state.values["result"]
                payload = {
                    "approval_id": approval_id,
                    "run_id": run_id,
                    "identity": identity,
                    "decision": decision,
                    "note": note,
                }
                result = self.graph.invoke(Command(resume=payload), config)
                return result["result"]
            except HRFailure as exc:
                return self._failure(run_id, exc, approval_id, identity=identity)

    def _failure(self, run_id, exc, approval_id=None, identity=None):
        error = exc.info.model_dump()
        if run_id:
            self.trace.event(run_id, "error", "workflow_failed", output=error)
            self.trace.audit(
                run_id,
                identity,
                "approval_operation" if approval_id else "review",
                "deny" if error["code"] == "policy_denied" else "error",
                error["code"],
                resource="hr.approval" if approval_id else "hr.leave",
                action="resume" if approval_id else "review",
                approval_id=approval_id,
            )
        return self._result(run_id, status="failed", approval_id=approval_id, error=error)

    def approvals(self, identity):
        who = _identity(identity)
        return self.repository.list_approvals(who) + self.repository.employee_requests(who, status=None)

    def attendance(self, identity, branch, date_from, date_to, run_id=None):
        run_id = run_id or "run_" + uuid4().hex
        output = self.agent.attendance(identity, branch, date_from, date_to, run_id)
        return self._result(
            run_id,
            output,
            "failed" if output.get("error") else "done",
            error=output.get("error"),
        )

    def close(self):
        self.tools.close()
        self._connection.close()
