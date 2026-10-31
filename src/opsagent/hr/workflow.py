"""Phase 1 HR proposal service: tool/skill execution with no HR writes."""

from pathlib import Path
from uuid import uuid4

from .agent import HRAgent, _identity
from .repository import HRRepository
from .tools import HRTools
from .trace import Trace


class HRWorkflow:
    def __init__(self, data_dir="var/uc03", fixture_dir="data/hr", llm=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repository = HRRepository(self.data_dir / "hr.db", fixture_dir)
        self.repository.seed()
        self.trace = Trace(self.data_dir / "traces")
        self.tools = HRTools(self.repository, self.trace)
        self.agent = HRAgent(self.tools, llm=llm)

    def review(
        self, identity, message, submitted_at, run_id=None, request_approval=False
    ):
        run_id = run_id or "run_" + uuid4().hex
        if request_approval:
            error = {
                "code": "validation_failed",
                "message": "Phase 1 only creates proposals; manager approval is introduced in task #38.",
                "retryable": False,
            }
            return {
                "run_id": run_id,
                "status": "failed",
                "output": {},
                "approval_id": None,
                "error": error,
            }
        output = self.agent.review(_identity(identity), message, submitted_at, run_id)
        error = output.get("error")
        return {
            "run_id": run_id,
            "status": "failed" if error else "done",
            "output": output,
            "approval_id": None,
            "error": error,
        }

    def close(self):
        """Repository opens and closes a SQLite connection per operation."""
