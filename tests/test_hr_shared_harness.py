"""Exercise real shared loop, registry, trace and approval boundaries."""

import json
from pathlib import Path

from opsagent.core.loop import AgentLoop
from opsagent.core.schemas import Identity as SharedIdentity
from opsagent.core.stop import StopReason
from opsagent.core.trace import read_trace
from opsagent.hr.harness import PlannedToolClient, config, registry_for
from opsagent.hr.schemas import Identity
from opsagent.hr.workflow import HRWorkflow
from opsagent.policy.audit import verify

ROOT = Path(__file__).resolve().parents[1]
STAFF = {"user_id": "emp_012", "department": "ops", "role": "staff", "branch": "q1"}


def test_web_workflow_executes_shared_loop_and_registry(tmp_path, monkeypatch):
    workflow = HRWorkflow(tmp_path, ROOT / "data/hr")
    calls = []
    original = AgentLoop.run

    def observed(self, *args, **kwargs):
        calls.append(type(self.registry).__module__)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AgentLoop, "run", observed)
    try:
        result = workflow.review(STAFF, "Cho em nghi phep nam ngay 02/11/2026.", "2026-10-31T09:00:00+07:00")
        assert result["status"] == "done"
        assert len(calls) >= 3 and set(calls) == {"opsagent.core.tools"}
        spans = read_trace(result["run_id"], tmp_path / "traces")
        assert any(span["name"] == "agent_loop.step" for span in spans)
        assert any(span["name"] == "agent_loop.end" and span["stop_reason"] == "done" for span in spans)
        assert all({"run_id", "span_id", "parent_span_id", "ts", "kind"} <= span.keys() for span in spans)
        assert verify(tmp_path / "traces/audit.jsonl").ok
        assert isinstance(Identity.model_validate(STAFF), SharedIdentity)
    finally:
        workflow.close()


def test_model_write_proposal_stops_before_handler(tmp_path, monkeypatch):
    workflow = HRWorkflow(tmp_path, ROOT / "data/hr")
    invoked = []
    monkeypatch.setitem(workflow.tools.handlers, "update_leave", lambda *a, **k: invoked.append(True))
    try:
        loop = AgentLoop(
            PlannedToolClient("hr_mcp.update_leave", {"approval_id": "fake"}),
            registry_for(workflow.tools, "run_write"),
            config(),
            tracer=workflow.trace.tracer("run_write", STAFF),
        )
        result = loop.run("Review leave", identity=Identity.model_validate(STAFF), run_id="run_write")
        assert result.stop_reason == StopReason.NEEDS_HUMAN
        assert result.handoff.pending_action.tool == "hr_mcp.update_leave"
        assert not invoked
        with workflow.repository.connect() as db:
            assert db.execute("SELECT count(*) FROM leave_updates").fetchone()[0] == 0
    finally:
        workflow.close()


def test_loop_provider_errors_and_payloads_are_redacted(tmp_path):
    workflow = HRWorkflow(tmp_path, ROOT / "data/hr")

    class Broken:
        def generate(self, *args, **kwargs):
            raise RuntimeError("private-provider-secret")

    try:
        loop = AgentLoop(
            Broken(),
            registry_for(workflow.tools, "run_private"),
            config(),
            tracer=workflow.trace.tracer("run_private", STAFF),
        )
        loop.run("Do not log my message", identity=Identity.model_validate(STAFF), run_id="run_private")
        workflow.trace.event(
            "run_private",
            "node",
            "privacy",
            STAFF,
            input={"message": "private-request", "email": "private@email.example"},
        )
        serialized = json.dumps(read_trace("run_private", tmp_path / "traces"))
        assert "private-provider-secret" not in serialized
        assert "private-request" not in serialized
        assert "private@email.example" not in serialized
    finally:
        workflow.close()
