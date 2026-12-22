"""Dispatch DAG và aggregate của UC-01 (spec UC-01 §3, issue #26 và #88).

policy_check_dispatch → dispatch ─┬─ Send(run_subtask, …) song song cho các subtask đã đủ phụ thuộc
                          ▲       └─ hết việc → aggregate
                          └──── run_subtask

Lý do: docs/design-notes.md "Điều phối subtask theo DAG".
"""

from __future__ import annotations

import contextvars
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langgraph.types import Send

from opsagent.core.schemas import ErrorInfo, Identity, OpsRequest, Subtask, SubtaskResult, merge_dict
from opsagent.core.trace import Tracer, new_id

AgentHandler = Callable[[Subtask, Identity], SubtaskResult]
# (identity, department, action) -> (được phép?, lý do)
PolicyCheck = Callable[[Identity, str, str], tuple[bool, str]]

_CURRENT_RUN_ID: ContextVar[str | None] = ContextVar("opsagent_dispatch_run_id", default=None)


def current_run_id() -> str | None:
    """Trả về `run_id` của phiên điều phối hiện tại trong luồng thực thi subtask (nếu có)."""
    return _CURRENT_RUN_ID.get()


SUBTASK_TIMEOUT_S = 60.0
RUN_TIMEOUT_S = 180.0
# Việc soạn dài: lịch Marketing gồm nhiều lời gọi LLM (soạn, chấm từng bài, viết lại) và chỉ ghi bản nháp.
SLOW_ACTION_TIMEOUT_S = {("marketing", "generate_content_plan"): 170.0}
TERMINAL = ("done", "failed", "skipped", "waiting_approval", "needs_confirmation")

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
    *,
    run_id: str | None = None,
) -> SubtaskResult:
    """Gọi agent phòng ban; lỗi, timeout hay kết quả sai kiểu đều thành `failed` của riêng subtask này."""
    handler = agents.get(task.department)
    if handler is None:
        return _failed(
            task, "internal", f"no agent for {task.department}", f"Agent phòng {task.department} chưa sẵn sàng."
        )
    box: dict[str, Any] = {}

    def target() -> None:
        token = _CURRENT_RUN_ID.set(run_id)
        try:
            box["res"] = handler(task, identity)
        except BaseException as exc:  # noqa: BLE001 - chuyển về luồng điều phối
            box["exc"] = exc
        finally:
            _CURRENT_RUN_ID.reset(token)

    # agent quá hạn vẫn có thể chạy tiếp ngầm; daemon để không giữ tiến trình lại khi thoát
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
                why = {
                    "waiting_approval": "đang chờ duyệt",
                    "needs_confirmation": "đang chờ bạn xác nhận",
                }.get(dep.status, f"bị {_status_vi(dep.status)}")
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


def _line(r: SubtaskResult, with_ids: bool = True) -> str:
    # `with_ids=False` (orchestrator agent): id việc con là nội bộ, người dùng không cần thấy
    return (
        f"[{r.subtask_id} · {_dept(r.department)}] {r.summary}" if with_ids else f"[{_dept(r.department)}] {r.summary}"
    )


def _single_answer(r: SubtaskResult) -> str:
    """Một việc duy nhất: trả một câu, không liệt kê theo nhóm."""
    if r.status == "waiting_approval" and r.approval_id:
        return f"{r.summary} (mã duyệt {r.approval_id})"
    if r.status == "failed" and r.error is not None and r.error.code != "policy_denied":
        return f"{r.summary} Lý do: {ERROR_LABELS.get(r.error.code, r.error.code)}."
    return r.summary  # policy_denied: summary đã nêu lý do


def render_answer(request: OpsRequest, results: dict[str, SubtaskResult], *, with_ids: bool = True) -> str:
    """Câu trả lời cuối: phần xong, chờ duyệt, lỗi (kèm lý do), bỏ qua (kèm lý do)."""
    rows = [results[t.id] for t in request.subtasks if t.id in results]
    if request.route == "single" and len(rows) == 1:
        return _single_answer(rows[0])
    groups: dict[str, list[str]] = {s: [] for s in TERMINAL}
    for r in rows:
        line = _line(r, with_ids)
        if r.status == "waiting_approval" and r.approval_id:
            line += f" (mã duyệt {r.approval_id})"
        if r.status == "failed" and r.error is not None:
            line += f" — lý do: {ERROR_LABELS.get(r.error.code, r.error.code)}"
        groups.setdefault(r.status, []).append(line)
    titles = {
        "done": "Đã xong",
        "waiting_approval": "Đang chờ duyệt",
        "needs_confirmation": "Chờ bạn xác nhận",
        "failed": "Bị lỗi",
        "skipped": "Bỏ qua",
    }
    n_ok = len(groups["done"]) + len(groups["waiting_approval"]) + len(groups["needs_confirmation"])
    parts = [f"Kết quả {n_ok}/{len(rows)} việc:"]
    for status, title in titles.items():
        if groups[status]:
            parts.append(f"{title}:")
            parts.extend(f"- {line}" for line in groups[status])
    return "\n".join(parts)


def _now() -> str:
    return datetime.now(UTC).isoformat()


FROM_PREFIX = "from:"
MAX_FILLED_STR = 500  # giá trị chuỗi điền từ việc trước dài hơn mức này không còn là "giá trị thô"
_MISSING = object()


def _is_raw_value(value: Any) -> bool:
    """Giá trị thô điền được vào `inputs`: chuỗi ngắn không rỗng hoặc số hữu hạn (không nhận bool, dict, list)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip()) and len(value) <= MAX_FILLED_STR
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def from_refs(value: Any) -> list[str] | None:
    """`"from:t1"` hoặc `"from:t1,t2"` -> danh sách id; giá trị không phải tham chiếu -> None."""
    if not (isinstance(value, str) and value.startswith(FROM_PREFIX)):
        return None
    return [r.strip() for r in value[len(FROM_PREFIX) :].split(",") if r.strip()]


def fill_from_inputs(task: Subtask, upstream: dict[str, SubtaskResult]) -> tuple[Subtask, str | None]:
    """Điền `from:<id>` trong `inputs` bằng giá trị thô lấy từ `output[<tên input>]` của việc trước đã `done`.

    Chỉ nhận chuỗi hoặc số; dict, list, bool, rỗng hay quá dài là không điền được. Không bọc thẻ: giá trị đi thẳng
    vào tham số của tool (review PR #192). Trả `(task đã điền, None)` hoặc `(task, lý do thất bại)`.
    """
    filled = dict(task.inputs)
    for key, value in task.inputs.items():
        refs = from_refs(value)
        if refs is None:
            continue
        found: Any = _MISSING
        why: list[str] = []
        for ref in refs:
            dep = upstream.get(ref) if ref in task.depends_on else None
            if dep is None:
                why.append(f"{ref} is not a finished dependency of {task.id}")
            elif dep.status != "done":
                why.append(f"{ref} ended as {dep.status}")
            elif (raw := dep.output.get(key, _MISSING)) is _MISSING:
                why.append(f"{ref} output has no '{key}'")
            elif not _is_raw_value(raw):
                why.append(f"{ref} output '{key}' is not a plain string or number")
            else:
                found = raw
                break
        if found is _MISSING:
            return task, f"cannot fill input '{key}' ({value}): " + "; ".join(why or ["no source given"])
        filled[key] = found
    if filled == task.inputs:
        return task, None
    return task.model_copy(update={"inputs": filled}), None


def _policy_decision(policy_check: PolicyCheck, identity: Identity, task: Subtask, run_id: str) -> tuple[bool, str]:
    """Một lần kiểm tầng 1 cho một subtask; lỗi của policy là từ chối (fail closed)."""
    try:
        check_subtask = getattr(policy_check, "check_subtask", None)
        if check_subtask is not None:
            return check_subtask(identity, task, run_id)
        return policy_check(identity, task.department, task.action)
    except Exception as exc:  # noqa: BLE001 - policy là lớp bảo mật: lỗi thì từ chối (fail closed)
        return False, f"policy check error: {type(exc).__name__}: {exc}"


def build_dispatch_nodes(
    agents: dict[str, AgentHandler],
    policy_check: PolicyCheck,
    tracer: Tracer | None = None,
    *,
    subtask_timeout_s: float = SUBTASK_TIMEOUT_S,
    run_timeout_s: float = RUN_TIMEOUT_S,
    resolve_inputs: bool = False,
) -> dict[str, Any]:
    """Trả về các node và hàm rẽ nhánh để router gắn vào graph.

    `resolve_inputs=True` (đường `delegate`): trước khi giao, điền `from:<id>` trong `inputs` bằng giá trị thô của
    việc trước rồi kiểm lại tầng 1 trên giá trị đã điền. Router để mặc định `False` nên hành vi không đổi.
    Khoá `delivered` của kết quả là tập id đã thật sự giao cho agent (có span `agent:<dept>`).
    """
    delivered: set[str] = set()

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
            allowed, reason = _policy_decision(policy_check, identity, task, state["run_id"])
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
        results = state.get("results") or {}
        return [
            Send(
                "run_subtask",
                {
                    "task": t,
                    "identity": state["identity"],
                    "run_id": state["run_id"],
                    "parent_span_id": state["dispatch_span_id"],
                    # run_id mà handler thấy; mặc định trùng run_id của trace (hành vi của router)
                    "handler_run_id": state.get("handler_run_id") or state["run_id"],
                    **({"upstream": {d: results[d] for d in t.depends_on if d in results}} if resolve_inputs else {}),
                },
            )
            for t in ready
        ]

    def refuse_before_delivery(payload: dict, task: Subtask) -> SubtaskResult | None:
        """Đường `delegate`: điền `from:<id>` rồi kiểm lại tầng 1; trả kết quả `failed` nếu không giao được."""
        t0 = time.perf_counter()
        filled, why = fill_from_inputs(task, payload.get("upstream") or {})
        if why is not None:
            trace(
                run_id=payload["run_id"],
                parent_span_id=payload["parent_span_id"],
                kind="node",
                name="resolve_inputs",
                agent="orchestrator",
                input={"subtask_id": task.id, "inputs": task.inputs},
                output={"ok": False, "reason": why},
                duration_ms=round((time.perf_counter() - t0) * 1000),
            )
            return _failed(task, "validation_failed", why, "Không lấy được giá trị từ việc trước.", retryable=False)
        if filled is task:
            return None
        allowed, reason = _policy_decision(policy_check, payload["identity"], filled, payload["run_id"])
        trace(
            run_id=payload["run_id"],
            parent_span_id=payload["parent_span_id"],
            kind="policy",
            name="policy.check",
            agent="orchestrator",
            input={
                "subtask_id": task.id,
                "department": task.department,
                "action": task.action,
                "phase": "filled_inputs",
            },
            output={"allowed": allowed, "reason": reason},
            duration_ms=round((time.perf_counter() - t0) * 1000),
        )
        if not allowed:
            return _failed(task, "policy_denied", reason, "Bạn không có quyền thực hiện việc này.")
        payload["task"] = filled
        return None

    def run_subtask(payload: dict) -> dict:
        task: Subtask = payload["task"]
        if resolve_inputs:
            refused = refuse_before_delivery(payload, task)
            if refused is not None:
                return {"results": {task.id: refused}}
            task = payload["task"]
        ts = _now()
        t0 = time.perf_counter()
        delivered.add(task.id)
        limit = subtask_timeout_s
        if subtask_timeout_s == SUBTASK_TIMEOUT_S:
            limit = SLOW_ACTION_TIMEOUT_S.get((task.department, task.action), subtask_timeout_s)
        res = call_agent(agents, task, payload["identity"], limit, run_id=payload.get("handler_run_id"))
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
        "delivered": delivered,
    }


@dataclass
class DispatchOutcome:
    """Kết quả một lần chạy DAG ngoài LangGraph (xem `run_subtasks`)."""

    results: dict[str, SubtaskResult]
    final_answer: str
    pending_approvals: list[str]
    dispatch_span_id: str
    layers: list[list[str]]
    delivered: list[str] = field(default_factory=list)  # id đã giao cho agent, dùng với `check_coordination_trace`


def run_subtasks(
    request: OpsRequest,
    identity: Identity,
    agents: dict[str, AgentHandler],
    policy_check: PolicyCheck,
    tracer: Tracer | None = None,
    *,
    run_id: str,
    handler_run_id: str | None = None,
    subtask_timeout_s: float = SUBTASK_TIMEOUT_S,
    run_timeout_s: float = RUN_TIMEOUT_S,
    resolve_inputs: bool = True,
) -> DispatchOutcome:
    """Chạy DAG subtask ngoài LangGraph bằng đúng các node của `build_dispatch_nodes`.

    Thứ tự y như graph: kiểm quyền từng việc → (bỏ qua việc có phụ thuộc không `done`; quá 3 phút không giao thêm) →
    giao song song các việc đủ phụ thuộc → lặp → `aggregate` ghi span `dispatch`. Không có bản cài đặt thứ hai của
    các luật này; hàm chỉ thay vai trò của LangGraph (gộp kết quả bằng cùng reducer, `Send` thành luồng song song).

    `run_id` là id của trace và audit; `handler_run_id` là id handler thấy qua `current_run_id()` (mặc định cùng
    `run_id`), để hai lần giao trong một run không trùng id phiên của handler.
    """
    nodes = build_dispatch_nodes(
        agents,
        policy_check,
        tracer,
        subtask_timeout_s=subtask_timeout_s,
        run_timeout_s=run_timeout_s,
        resolve_inputs=resolve_inputs,
    )
    state: dict[str, Any] = {
        "request": request,
        "identity": identity,
        "run_id": run_id,
        "results": {},
        "pending_approvals": [],
    }
    if handler_run_id:
        state["handler_run_id"] = handler_run_id

    def merge(update: dict) -> None:
        for key, value in update.items():
            state[key] = merge_dict(state.get(key) or {}, value) if key == "results" else value

    merge(nodes["policy_check_dispatch"](state))
    while True:
        merge(nodes["dispatch"](state))
        sends = nodes["after_dispatch"](state)
        if isinstance(sends, str):  # "aggregate": hết việc
            break
        with ThreadPoolExecutor(max_workers=len(sends), thread_name_prefix="dispatch") as pool:
            futures = [pool.submit(contextvars.copy_context().run, nodes["run_subtask"], s.arg) for s in sends]
            for fut in futures:
                merge(fut.result())
    merge(nodes["aggregate"](state))
    return DispatchOutcome(
        results=state["results"],
        final_answer=state["final_answer"],
        pending_approvals=state["pending_approvals"],
        dispatch_span_id=state["dispatch_span_id"],
        layers=state["dispatch_layers"],
        delivered=[t.id for t in request.subtasks if t.id in nodes["delivered"]],
    )
