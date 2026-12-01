"""Dispatch DAG và aggregate của UC-01 (spec UC-01 §3, issue #26 và #88).

policy_check_dispatch → dispatch ─┬─ Send(run_subtask, …) song song cho các subtask đã đủ phụ thuộc
                          ▲       └─ hết việc → aggregate
                          └──── run_subtask

- `policy_check_dispatch` gọi `policy_check(identity, dept, action)` cho từng subtask (tầng 1 của UC-09);
  subtask bị từ chối thành `failed` với `policy_denied`, không giao cho agent.
- `dispatch` là bộ lập lịch: subtask phụ thuộc một subtask không `done` thì chuyển `skipped` kèm lý do;
  các subtask còn lại đã đủ phụ thuộc được giao song song bằng `Send`.
- `run_subtask` gọi agent phòng ban với `Subtask` và `Identity` gốc, có timeout; mọi exception chỉ đánh
  dấu subtask đó `failed`, không làm hỏng run.
- `aggregate` viết câu trả lời bằng mẫu cố định để luôn nêu đúng phần xong, lỗi, bỏ qua, chờ duyệt.

Coordination trace: span `dispatch` bao cả DAG, mỗi subtask có span con `agent:<dept>` với
`agent`, `input`, `output`, `duration_ms`; mỗi lần kiểm quyền có span `policy`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langgraph.types import Send

from opsagent.core.schemas import ErrorInfo, Identity, OpsRequest, Subtask, SubtaskResult
from opsagent.core.trace import Tracer, new_id

AgentHandler = Callable[[Subtask, Identity], SubtaskResult]
# (identity, department, action) -> (được phép?, lý do)
PolicyCheck = Callable[[Identity, str, str], tuple[bool, str]]

SUBTASK_TIMEOUT_S = 60.0
RUN_TIMEOUT_S = 180.0
TERMINAL = ("done", "failed", "skipped", "waiting_approval")

# Lý do lỗi cho người dùng đọc, theo ErrorInfo.code
ERROR_LABELS = {
    "tool_timeout": "hệ thống phòng ban phản hồi quá lâu",
    "tool_error": "công cụ của phòng ban báo lỗi",
    "policy_denied": "bạn không có quyền thực hiện việc này",
    "validation_failed": "dữ liệu đầu vào không hợp lệ",
    "not_found": "không tìm thấy dữ liệu",
    "internal": "lỗi nội bộ",
}
DEPT_LABELS = {
    "ops": "kho",
    "sales": "bán hàng",
    "finance": "kế toán",
    "hr": "nhân sự",
    "marketing": "marketing",
    "cs": "CSKH",
}


def _failed(task: Subtask, code: str, message: str, summary: str, retryable: bool | None = None) -> SubtaskResult:
    return SubtaskResult(
        subtask_id=task.id,
        department=task.department,
        status="failed",
        summary=summary,
        error=ErrorInfo(
            code=code, message=message, retryable=code == "tool_timeout" if retryable is None else retryable
        ),
    )


def _skipped(task: Subtask, summary: str) -> SubtaskResult:
    return SubtaskResult(subtask_id=task.id, department=task.department, status="skipped", summary=summary)


def call_agent(
    agents: dict[str, AgentHandler],
    task: Subtask,
    identity: Identity,
    timeout_s: float = SUBTASK_TIMEOUT_S,
) -> SubtaskResult:
    """Gọi agent phòng ban; lỗi, timeout hay kết quả sai kiểu đều thành `failed` của riêng subtask này."""
    handler = agents.get(task.department)
    if handler is None:
        return _failed(
            task, "internal", f"no agent for {task.department}", f"Agent phòng {task.department} chưa sẵn sàng."
        )
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["res"] = handler(task, identity)
        except BaseException as exc:  # noqa: BLE001 - chuyển về luồng điều phối
            box["exc"] = exc

    # luồng daemon: agent treo không giữ tiến trình lại khi thoát. Python không dừng được luồng đang chạy,
    # nên agent quá hạn vẫn có thể chạy tiếp ngầm (xem mục Giới hạn trong AGENTS.md)
    worker = threading.Thread(target=target, name=f"agent-{task.department}-{task.id}", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        # không retry: lời gọi ghi có thể vẫn hoàn tất sau khi đã báo lỗi
        return _failed(
            task,
            "tool_timeout",
            f"agent {task.department} exceeded {timeout_s:.0f}s",
            "Hết thời gian chờ.",
            retryable=False,
        )
    exc = box.get("exc")
    if isinstance(exc, TimeoutError):
        return _failed(task, "tool_timeout", f"{type(exc).__name__}: {exc}", "Hết thời gian chờ.")
    if exc is not None:
        # exception mang `code` hợp lệ (ví dụ lỗi tool đã chuẩn hoá) thì giữ code đó
        code = getattr(exc, "code", None)
        code = code if code in ERROR_LABELS else "internal"
        return _failed(task, code, f"{type(exc).__name__}: {exc}", "Agent gặp lỗi khi xử lý.")
    res = box.get("res")
    if not isinstance(res, SubtaskResult):
        return _failed(
            task,
            "internal",
            f"agent returned {type(res).__name__}, not SubtaskResult",
            "Agent trả kết quả sai định dạng.",
        )
    # id và phòng ban do orchestrator quyết, agent không đổi được
    return res.model_copy(update={"subtask_id": task.id, "department": task.department})


def ready_and_skipped(
    request: OpsRequest, results: dict[str, SubtaskResult]
) -> tuple[list[Subtask], dict[str, SubtaskResult]]:
    """Subtask sẵn sàng chạy và subtask phải bỏ qua vì phụ thuộc không `done`.

    Bỏ qua lan truyền: bản ghi `skipped` mới được tính ngay để subtask phía sau cũng bị bỏ qua.
    """
    known = dict(results)
    skipped: dict[str, SubtaskResult] = {}
    changed = True
    while changed:
        changed = False
        for task in request.subtasks:
            if task.id in known:
                continue
            bad = [d for d in task.depends_on if d in known and known[d].status != "done"]
            if bad:
                dep = known[bad[0]]
                why = "đang chờ duyệt" if dep.status == "waiting_approval" else f"bị {_status_vi(dep.status)}"
                skipped[task.id] = _skipped(task, f"Bỏ qua vì việc {dep.subtask_id} ({_dept(dep.department)}) {why}.")
                known[task.id] = skipped[task.id]
                changed = True
    ready = [
        t
        for t in request.subtasks
        if t.id not in known and all(d in known and known[d].status == "done" for d in t.depends_on)
    ]
    return ready, skipped


def topo_order(request: OpsRequest) -> list[list[str]]:
    """Các tầng của DAG theo thứ tự topo (tầng sau chỉ phụ thuộc tầng trước); dùng cho trace và test."""
    left = {t.id: set(t.depends_on) for t in request.subtasks}
    layers: list[list[str]] = []
    done: set[str] = set()
    while left:
        layer = sorted(i for i, deps in left.items() if deps <= done)
        if not layer:  # OpsRequest đã chặn vòng; phòng hờ để không lặp vô hạn
            raise ValueError("cyclic depends_on")
        layers.append(layer)
        done |= set(layer)
        for i in layer:
            del left[i]
    return layers


def _status_vi(status: str) -> str:
    return {"failed": "lỗi", "skipped": "bỏ qua"}.get(status, status)


def _dept(dept: str) -> str:
    return DEPT_LABELS.get(dept, dept)


def _line(r: SubtaskResult) -> str:
    return f"[{r.subtask_id} · {_dept(r.department)}] {r.summary}"


def _single_answer(r: SubtaskResult) -> str:
    """Một việc duy nhất: trả một câu, không liệt kê theo nhóm."""
    if r.status == "waiting_approval" and r.approval_id:
        return f"{r.summary} (mã duyệt {r.approval_id})"
    if r.status == "failed" and r.error is not None and r.error.code != "policy_denied":
        return f"{r.summary} Lý do: {ERROR_LABELS.get(r.error.code, r.error.code)}."
    return r.summary  # policy_denied: summary đã nêu lý do


def render_answer(request: OpsRequest, results: dict[str, SubtaskResult]) -> str:
    """Câu trả lời cuối: phần xong, chờ duyệt, lỗi (kèm lý do), bỏ qua (kèm lý do)."""
    rows = [results[t.id] for t in request.subtasks if t.id in results]
    if request.route == "single" and len(rows) == 1:
        return _single_answer(rows[0])
    groups: dict[str, list[str]] = {s: [] for s in TERMINAL}
    for r in rows:
        line = _line(r)
        if r.status == "waiting_approval" and r.approval_id:
            line += f" (mã duyệt {r.approval_id})"
        if r.status == "failed" and r.error is not None:
            line += f" — lý do: {ERROR_LABELS.get(r.error.code, r.error.code)}"
        groups.setdefault(r.status, []).append(line)
    titles = {
        "done": "Đã xong",
        "waiting_approval": "Đang chờ duyệt",
        "failed": "Bị lỗi",
        "skipped": "Bỏ qua",
    }
    n_ok = len(groups["done"]) + len(groups["waiting_approval"])
    parts = [f"Kết quả {n_ok}/{len(rows)} việc:"]
    for status, title in titles.items():
        if groups[status]:
            parts.append(f"{title}:")
            parts.extend(f"- {line}" for line in groups[status])
    return "\n".join(parts)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def build_dispatch_nodes(
    agents: dict[str, AgentHandler],
    policy_check: PolicyCheck,
    tracer: Tracer | None = None,
    *,
    subtask_timeout_s: float = SUBTASK_TIMEOUT_S,
    run_timeout_s: float = RUN_TIMEOUT_S,
) -> dict[str, Any]:
    """Trả về các node và hàm rẽ nhánh để router gắn vào graph."""

    def trace(**record: Any) -> None:
        if tracer is not None:
            tracer.span(**record)

    def policy_check_dispatch(state: dict) -> dict:
        req: OpsRequest = state["request"]
        identity: Identity = state["identity"]
        span_id = new_id()
        denied: dict[str, SubtaskResult] = {}
        for task in req.subtasks:
            t0 = time.perf_counter()
            try:
                check_subtask = getattr(policy_check, "check_subtask", None)
                if check_subtask is not None:
                    allowed, reason = check_subtask(identity, task, state["run_id"])
                else:
                    allowed, reason = policy_check(identity, task.department, task.action)
            except Exception as exc:  # noqa: BLE001 - policy là lớp bảo mật: lỗi thì từ chối (fail closed)
                allowed, reason = False, f"policy check error: {type(exc).__name__}: {exc}"
            trace(
                run_id=state["run_id"],
                parent_span_id=span_id,
                kind="policy",
                name="policy.check",
                agent="orchestrator",
                input={"subtask_id": task.id, "department": task.department, "action": task.action},
                output={"allowed": allowed, "reason": reason},
                duration_ms=round((time.perf_counter() - t0) * 1000),
            )
            if not allowed:
                denied[task.id] = _failed(task, "policy_denied", reason, "Bạn không có quyền thực hiện việc này.")
        return {
            "results": denied,
            "dispatch_span_id": span_id,
            "dispatch_ts": _now(),
            "dispatch_started": time.time(),
            "dispatch_layers": topo_order(req),
        }

    def dispatch(state: dict) -> dict:
        req: OpsRequest = state["request"]
        results = state.get("results") or {}
        ready, skipped = ready_and_skipped(req, results)
        if ready and time.time() - state["dispatch_started"] > run_timeout_s:
            for t in ready:
                skipped[t.id] = _skipped(t, "Bỏ qua vì yêu cầu đã chạy quá 3 phút.")
        return {"results": skipped} if skipped else {}

    def after_dispatch(state: dict) -> list[Send] | str:
        ready, _ = ready_and_skipped(state["request"], state.get("results") or {})
        if not ready:
            return "aggregate"
        return [
            Send(
                "run_subtask",
                {
                    "task": t,
                    "identity": state["identity"],
                    "run_id": state["run_id"],
                    "parent_span_id": state["dispatch_span_id"],
                },
            )
            for t in ready
        ]

    def run_subtask(payload: dict) -> dict:
        task: Subtask = payload["task"]
        ts = _now()
        t0 = time.perf_counter()
        res = call_agent(agents, task, payload["identity"], subtask_timeout_s)
        trace(
            ts=ts,
            run_id=payload["run_id"],
            parent_span_id=payload["parent_span_id"],
            kind="node",
            name=f"agent:{task.department}",
            agent=task.department,
            input={"subtask": task.model_dump(), "identity": payload["identity"].model_dump()},
            output=res.model_dump(),
            duration_ms=round((time.perf_counter() - t0) * 1000),
        )
        return {"results": {task.id: res}}

    def aggregate(state: dict) -> dict:
        req: OpsRequest = state["request"]
        results = state.get("results") or {}
        approvals = [results[t.id].approval_id for t in req.subtasks if t.id in results and results[t.id].approval_id]
        trace(
            ts=state.get("dispatch_ts") or _now(),
            run_id=state["run_id"],
            span_id=state.get("dispatch_span_id") or new_id(),
            parent_span_id=None,
            kind="node",
            name="dispatch",
            agent="orchestrator",
            input={"subtasks": [t.model_dump() for t in req.subtasks], "layers": state.get("dispatch_layers")},
            output={tid: r.status for tid, r in results.items()},
            duration_ms=round((time.time() - state.get("dispatch_started", time.time())) * 1000),
        )
        return {
            "final_answer": render_answer(req, results),
            "pending_approvals": [*(state.get("pending_approvals") or []), *approvals],
        }

    return {
        "policy_check_dispatch": policy_check_dispatch,
        "dispatch": dispatch,
        "after_dispatch": after_dispatch,
        "run_subtask": run_subtask,
        "aggregate": aggregate,
    }
