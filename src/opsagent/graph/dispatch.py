"""Dispatch DAG và aggregate cho route `multi` của UC-01 (spec UC-01 §3, issue #26).

Chạy theo từng đợt: nút `dispatch` tính các subtask đã đủ phụ thuộc rồi gửi song song bằng
`Send("run_subtask", ...)`; xong một đợt quay lại `dispatch` cho tới khi không còn subtask chờ,
khi đó sang `aggregate`.

- Kiểm quyền tầng 1 (UC-09) chạy cho từng subtask trước khi gửi; bị chặn thì `failed`/`policy_denied`.
- Subtask phụ thuộc vào subtask không `done` (lỗi, bị bỏ qua, đang chờ duyệt) chuyển `skipped`.
- Agent ném lỗi hoặc quá `SUBTASK_TIMEOUT_S` chỉ làm hỏng subtask đó, không làm hỏng cả run.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from langgraph.types import Send

from opsagent.core.schemas import ErrorInfo, Identity, Subtask, SubtaskResult

SUBTASK_TIMEOUT_S = 60

AgentHandler = Callable[[Subtask, Identity], SubtaskResult]
PolicyCheck = Callable[[Identity, str, str], tuple[bool, str]]

DEPT_LABELS = {
    "ops": "Vận hành",
    "hr": "Nhân sự",
    "finance": "Kế toán",
    "sales": "Kinh doanh",
    "marketing": "Marketing",
    "cs": "CSKH",
}
TERMINAL = {"done", "failed", "skipped", "waiting_approval"}


def _failed(task: Subtask, code: str, message: str, summary: str, retryable: bool = False) -> SubtaskResult:
    return SubtaskResult(
        subtask_id=task.id,
        department=task.department,
        status="failed",
        summary=summary,
        error=ErrorInfo(code=code, message=message, retryable=retryable),
    )


def check_policy(task: Subtask, identity: Identity, policy_check: PolicyCheck) -> SubtaskResult | None:
    """Tầng 1 của UC-09. Trả về kết quả `failed` nếu bị chặn, None nếu được phép."""
    try:
        allowed, reason = policy_check(identity, task.department, task.action)
    except Exception as exc:  # fail closed
        allowed, reason = False, f"policy check error: {exc}"
    if allowed:
        return None
    return _failed(task, "policy_denied", reason, "Bạn không có quyền thực hiện việc này.")


def run_agent(
    task: Subtask,
    identity: Identity,
    agents: dict[str, AgentHandler],
    timeout_s: float = SUBTASK_TIMEOUT_S,
) -> SubtaskResult:
    """Gọi agent phòng ban; mọi lỗi được chuyển thành SubtaskResult `failed`."""
    handler = agents.get(task.department)
    if handler is None:
        return _failed(
            task, "internal", f"no agent for {task.department}", f"Agent phòng {task.department} chưa sẵn sàng."
        )
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        res = pool.submit(handler, task, identity).result(timeout=timeout_s)
    except FutureTimeout:
        return _failed(task, "tool_timeout", f"subtask exceeded {timeout_s}s", "Quá thời gian xử lý.", retryable=True)
    except Exception as exc:
        return _failed(task, "internal", f"{type(exc).__name__}: {exc}", "Gặp lỗi khi xử lý.")
    finally:
        pool.shutdown(wait=False)
    if not isinstance(res, SubtaskResult):
        return _failed(task, "internal", "agent returned invalid result", "Gặp lỗi khi xử lý.")
    return res


def plan_wave(
    subtasks: list[Subtask], results: dict[str, SubtaskResult]
) -> tuple[dict[str, SubtaskResult], list[Subtask]]:
    """Một bước lập lịch: trả về (kết quả `skipped` mới, các subtask sẵn sàng chạy).

    Lặp tới điểm cố định để việc bỏ qua lan theo chuỗi phụ thuộc trong cùng một bước.
    """
    done = dict(results)
    skipped: dict[str, SubtaskResult] = {}
    changed = True
    while changed:
        changed = False
        for t in subtasks:
            if t.id in done:
                continue
            blockers = [d for d in t.depends_on if d in done and done[d].status != "done"]
            if blockers:
                reason = ", ".join(f"{d} ({done[d].status})" for d in blockers)
                res = SubtaskResult(
                    subtask_id=t.id,
                    department=t.department,
                    status="skipped",
                    summary=f"Bỏ qua vì việc phụ thuộc chưa hoàn tất: {reason}.",
                )
                done[t.id] = skipped[t.id] = res
                changed = True
    ready = [t for t in subtasks if t.id not in done and all(d in done for d in t.depends_on)]
    return skipped, ready


def aggregate_answer(subtasks: list[Subtask], results: dict[str, SubtaskResult]) -> str:
    """Câu trả lời cuối: phần xong, phần chờ duyệt, phần lỗi / bỏ qua kèm lý do."""

    def line(t: Subtask) -> str:
        res = results.get(t.id)
        summary = res.summary if res else "Chưa có kết quả."
        return f"- [{t.id}] {DEPT_LABELS.get(t.department, t.department)}: {summary}"

    groups = {
        "done": ("Đã xong", []),
        "waiting_approval": ("Đang chờ duyệt", []),
        "failed": ("Bị lỗi", []),
        "skipped": ("Bỏ qua", []),
    }
    for t in subtasks:
        status = results[t.id].status if t.id in results else "failed"
        groups.get(status, groups["failed"])[1].append(t)

    n_ok = len(groups["done"][1]) + len(groups["waiting_approval"][1])
    head = (
        "Mình đã xử lý xong toàn bộ yêu cầu."
        if n_ok == len(subtasks)
        else f"Mình đã xử lý được {n_ok}/{len(subtasks)} việc; phần còn lại cần bạn xem lại."
    )
    parts = [head]
    for title, tasks in groups.values():
        if tasks:
            parts.append(f"{title}:\n" + "\n".join(line(t) for t in tasks))
    return "\n\n".join(parts)


def add_dispatch_nodes(g, agents: dict[str, AgentHandler], policy_check: PolicyCheck, timeout_s: float):
    """Gắn các nút `dispatch`, `run_subtask`, `aggregate` vào graph; điểm vào là `dispatch`."""

    def dispatch_node(state) -> dict:
        req = state["request"]
        results = state.get("results") or {}
        new: dict[str, SubtaskResult] = {}
        # Kiểm quyền tầng 1 cho mọi subtask ngay lần đầu
        for t in req.subtasks:
            if t.id not in results:
                denied = check_policy(t, state["identity"], policy_check)
                if denied:
                    new[t.id] = denied
        skipped, _ = plan_wave(req.subtasks, {**results, **new})
        new.update(skipped)
        return {"results": new} if new else {}

    def route_wave(state):
        req = state["request"]
        _, ready = plan_wave(req.subtasks, state.get("results") or {})
        if not ready:
            return "aggregate"
        return [Send("run_subtask", {"task": t, "identity": state["identity"]}) for t in ready]

    def run_subtask_node(payload: dict) -> dict:
        task = payload["task"]
        return {"results": {task.id: run_agent(task, payload["identity"], agents, timeout_s)}}

    def aggregate_node(state) -> dict:
        req = state["request"]
        results = state.get("results") or {}
        approvals = [r.approval_id for r in results.values() if r.approval_id]
        errors = [r.error for r in results.values() if r.status == "failed" and r.error]
        update: dict = {"final_answer": aggregate_answer(req.subtasks, results), "errors": errors}
        if approvals:
            update["pending_approvals"] = [*state.get("pending_approvals", []), *approvals]
        return update

    g.add_node("dispatch", dispatch_node)
    g.add_node("run_subtask", run_subtask_node)
    g.add_node("aggregate", aggregate_node)
    g.add_conditional_edges("dispatch", route_wave, ["run_subtask", "aggregate"])
    g.add_edge("run_subtask", "dispatch")
