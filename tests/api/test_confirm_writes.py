"""Chế độ web: việc ghi của trợ lý dừng ở bản nháp `needs_confirmation`, không ghi gì cho tới khi người dùng bấm Tạo."""

from pathlib import Path

from opsagent.api.demo_agent import _confirm_writes
from opsagent.core.schemas import Identity, OpsRequest, Subtask, SubtaskResult
from opsagent.graph.dispatch import ready_and_skipped, render_answer

ROOT = Path(__file__).resolve().parents[2]
ME = Identity(user_id="emp_002", department="hr", role="manager", branch="hq", channel="web", channel_user_id="t")


def _inner_called():
    calls = []

    def inner(subtask, identity):
        calls.append(subtask.action)
        return SubtaskResult(subtask_id=subtask.id, department=subtask.department, status="done", summary="ran")

    return inner, calls


def test_write_actions_become_drafts_and_reads_pass_through(tmp_path):
    inner, calls = _inner_called()
    agents = _confirm_writes({"hr": inner, "ops": inner}, tmp_path)
    draft = agents["hr"](
        Subtask(id="t1", department="hr", action="create_employee", inputs={"name": "Nhân vật Mai Mộc"}), ME
    )
    assert draft.status == "needs_confirmation" and calls == []
    d = draft.output["draft"]
    assert d["action"] == "hr.create_employee" and d["inputs"]["joined_date"] == "" and d["inputs"]["role"] == ""
    assert set(d["missing"]) == {"department", "role", "branch", "joined_date"}
    read = agents["hr"](Subtask(id="t2", department="hr", action="get_leave_balance", inputs={}), ME)
    assert read.status == "done" and calls == ["get_leave_balance"]
    leave = agents["hr"](Subtask(id="t3", department="hr", action="review_leave", inputs={"message": "Nghỉ 2/11"}), ME)
    assert leave.status == "needs_confirmation"
    assert leave.output["draft"]["inputs"]["reason"] == ""
    assert set(leave.output["draft"]["missing"]) == {"reason", "date_from", "date_to", "leave_type", "session"}


def test_payment_with_invoice_file_keeps_reconcile_flow(tmp_path):
    inner, calls = _inner_called()
    agents = _confirm_writes({"finance": inner}, tmp_path)
    res = agents["finance"](
        Subtask(id="t1", department="finance", action="prepare_payment", inputs={"file": "a.pdf"}), ME
    )
    assert res.status == "done" and calls == ["prepare_payment"]


def test_dependents_are_skipped_while_waiting_for_confirmation():
    req = OpsRequest(
        intent="order",
        route="multi",
        subtasks=[
            Subtask(id="t1", department="ops", action="create_stock_request", inputs={}),
            Subtask(id="t2", department="finance", action="prepare_payment", inputs={}, depends_on=["t1"]),
        ],
    )
    t1 = SubtaskResult(
        subtask_id="t1", department="ops", status="needs_confirmation", summary="Đã soạn phiếu nhập kho."
    )
    ready, skipped = ready_and_skipped(req, {"t1": t1})
    assert ready == [] and "chờ bạn xác nhận" in skipped["t2"].summary
    answer = render_answer(req, {"t1": t1, **skipped})
    assert "Chờ bạn xác nhận" in answer and "Kết quả 1/2" in answer
