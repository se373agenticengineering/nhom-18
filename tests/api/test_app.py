"""Test endpoint FastAPI + SSE bằng TestClient (#68)."""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opsagent.api.runs_app import _module_app, create_app
from opsagent.core.loop import LoopResult, Tracer
from opsagent.core.schemas import Identity, Usage
from opsagent.core.stop import StopReason
from opsagent.service import RunService, WorkflowAgent, dev_identity


def parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if fields:
            events.append({"event": fields["event"], "id": int(fields["id"]), **json.loads(fields["data"])})
    return events


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(RunService(allow_echo=True), dev=True))


def test_index_page_has_form_and_eventsource(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert "EventSource" in r.text and 'id="msg"' in r.text


def test_create_run_streams_steps_and_finishes_with_echo_agent(client: TestClient):
    r = client.post("/runs", json={"message": "Em xin nghỉ phép 2 ngày"})
    assert r.status_code == 202
    run_id = r.json()["run_id"]
    assert r.json()["events_url"] == f"/runs/{run_id}/events"

    with client.stream("GET", f"/runs/{run_id}/events") as s:
        assert s.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(s.read().decode("utf-8"))

    kinds = [e["event"] for e in events]
    assert kinds[0] == "run_started" and kinds[-1] == "run_finished"
    assert [e["id"] for e in events] == list(range(len(events)))
    steps = [e["data"] for e in events if e["event"] == "step" and e["data"]["name"] == "agent_loop.step"]
    assert len(steps) == 2
    assert steps[0]["input"]["tool_calls"][0]["name"] == "count_words"
    assert steps[-1]["stop_reason"] == "done"
    final = events[-1]["data"]
    assert final["stop_reason"] == "done" and "(6 từ)" in final["answer"]

    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished"
    assert run["identity"]["user_id"] == "emp_017"  # danh tính dev mặc định
    assert run["result"]["answer"] == final["answer"]


def test_identity_from_body_reaches_agent():
    seen: dict[str, Any] = {}

    class SpyAgent:
        def run(self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict) -> LoopResult:
            seen.update(identity=identity, run_id=run_id, inputs=inputs)
            tracer.span(kind="node", name="agent_loop.step", step=1, stop_reason="done")
            return LoopResult(run_id=run_id, stop_reason=StopReason.DONE, answer="ok", steps=1, usage=Usage())

    client = TestClient(create_app(RunService(SpyAgent(), background=False), dev=True))
    identity = dev_identity(user_id="emp_005", department="ops", role="manager").model_dump()
    body = {"message": "x", "identity": identity, "inputs": {"k": 1}}
    run_id = client.post("/runs", json=body).json()["run_id"]
    assert seen["run_id"] == run_id
    assert seen["identity"].department == "ops" and seen["identity"].role == "manager"
    assert seen["inputs"] == {"k": 1}
    assert client.get(f"/runs/{run_id}").json()["status"] == "finished"


def test_agent_run_is_audited_as_assistant():
    """Lượt chạy của trợ lý đặt via=assistant tường minh quanh agent; ngoài lượt chạy thì không có."""
    from opsagent.policy import audit

    seen: list[str | None] = []

    class SpyAgent:
        def run(self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict) -> LoopResult:
            seen.append(audit.current_via())
            return LoopResult(run_id=run_id, stop_reason=StopReason.DONE, answer="ok", steps=1, usage=Usage())

    client = TestClient(create_app(RunService(SpyAgent(), background=False), dev=True))
    client.post("/runs", json={"message": "x"})
    assert seen == ["assistant"] and audit.current_via() is None


def test_agent_crash_is_reported_not_hung():
    class Broken:
        def run(self, *a: Any, **kw: Any) -> LoopResult:
            raise RuntimeError("llm down")

    client = TestClient(create_app(RunService(Broken()), dev=True))
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    with client.stream("GET", f"/runs/{run_id}/events") as s:
        events = parse_sse(s.read().decode("utf-8"))
    assert events[-1]["event"] == "run_failed"
    assert events[-1]["data"]["error"]["code"] == "internal"
    assert "llm down" in events[-1]["data"]["error"]["message"]
    assert client.get(f"/runs/{run_id}").json()["status"] == "failed"


def test_late_subscriber_gets_full_history():
    client = TestClient(create_app(RunService(background=False, allow_echo=True), dev=True))
    run_id = client.post("/runs", json={"message": "một hai"}).json()["run_id"]
    with client.stream("GET", f"/runs/{run_id}/events") as s:
        events = parse_sse(s.read().decode("utf-8"))
    assert events[0]["event"] == "run_started" and events[-1]["event"] == "run_finished"


def test_heartbeat_while_agent_is_slow():
    gate = threading.Event()

    class Slow:
        def run(self, message: str, *, identity: Identity, run_id: str, tracer: Tracer, inputs: dict) -> LoopResult:
            gate.wait(5)
            return LoopResult(run_id=run_id, stop_reason=StopReason.DONE, answer="xong", steps=1, usage=Usage())

    client = TestClient(create_app(RunService(Slow()), dev=True, heartbeat_s=0.05))
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    chunks = []
    with client.stream("GET", f"/runs/{run_id}/events") as s:
        for line in s.iter_lines():
            chunks.append(line)
            if line == ": heartbeat":
                gate.set()
    assert ": heartbeat" in chunks
    assert any(c == "event: run_finished" for c in chunks)


@pytest.mark.parametrize("path", ["/runs/run_missing", "/runs/run_missing/events"])
def test_unknown_run_is_404(client: TestClient, path: str):
    assert client.get(path).status_code == 404


def test_empty_message_is_422(client: TestClient):
    assert client.post("/runs", json={"message": ""}).status_code == 422


def test_partial_identity_is_422(client: TestClient):
    body = {"message": "x", "identity": {"user_id": "emp_005", "department": "ops"}}
    assert client.post("/runs", json=body).status_code == 422


class FakeHRWorkflow:
    """Giả lập chữ ký `HRWorkflow` của PR #112: review(identity_dict, message, submitted_at, run_id=...) -> dict."""

    def __init__(self, error: dict | None = None):
        self.calls: list[tuple] = []
        self.error, self.closed = error, False

    def review(self, identity, message, submitted_at, run_id=None, request_approval=False):
        self.calls.append((identity, message, submitted_at, run_id))
        output = {} if self.error else {"recommendation": "approve", "requested_days": 2}
        status = "failed" if self.error else "done"
        return {"run_id": run_id, "status": status, "output": output, "approval_id": None, "error": self.error}

    def close(self):
        self.closed = True


def test_workflow_agent_runs_hr_workflow_shape():
    wf = FakeHRWorkflow()
    with TestClient(create_app(RunService(WorkflowAgent(wf, name="hr"), background=False), dev=True)) as client:
        body = {"message": "Em xin nghỉ 2 ngày", "inputs": {"submitted_at": "2026-11-03T09:00:00+07:00"}}
        run_id = client.post("/runs", json=body).json()["run_id"]
        with client.stream("GET", f"/runs/{run_id}/events") as s:
            events = parse_sse(s.read().decode("utf-8"))
        run = client.get(f"/runs/{run_id}").json()
    identity, message, submitted_at, called_run_id = wf.calls[0]
    assert identity["user_id"] == "emp_017" and isinstance(identity, dict)
    assert (message, submitted_at, called_run_id) == ("Em xin nghỉ 2 ngày", "2026-11-03T09:00:00+07:00", run_id)
    assert [e["event"] for e in events] == ["run_started", "step", "run_finished"]
    assert events[1]["data"]["name"] == "hr.review"
    assert events[1]["data"]["output"] == {"status": "done", "error": None}  # không lộ dữ liệu nhân viên qua SSE
    assert run["status"] == "finished" and run["result"]["output"]["recommendation"] == "approve"
    assert wf.closed  # lifespan đóng workflow


def test_workflow_business_error_marks_run_failed():
    wf = FakeHRWorkflow(error={"code": "policy_denied", "message": "no", "retryable": False})
    client = TestClient(create_app(RunService(WorkflowAgent(wf), background=False), dev=True))
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "failed" and run["error"] == {"code": "policy_denied", "message": "no", "retryable": False}
    assert wf.calls[0][2]  # submitted_at mặc định theo giờ VN


def test_service_without_agent_requires_explicit_echo():
    with pytest.raises(ValueError):
        RunService()


def test_non_dev_app_requires_service_and_identity_provider(monkeypatch: pytest.MonkeyPatch):
    with pytest.raises(ValueError):
        create_app(RunService(allow_echo=True))
    monkeypatch.delenv("OPSAGENT_DEV", raising=False)
    assert _module_app() is None
    monkeypatch.setenv("OPSAGENT_DEV", "1")
    assert _module_app() is not None


def test_identity_provider_overrides_body():
    gateway = dev_identity(user_id="emp_002", channel_user_id="sess_1")
    client = TestClient(create_app(RunService(background=False, allow_echo=True), identity_provider=lambda r: gateway))
    assert client.post("/runs", json={"message": "x", "identity": dev_identity().model_dump()}).status_code == 400
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    assert client.get(f"/runs/{run_id}").json()["identity"]["user_id"] == "emp_002"


def test_dev_mode_rejects_remote_client_even_with_localhost_host_header():
    app = create_app(RunService(allow_echo=True), dev=True)
    remote = TestClient(app, client=("10.0.0.5", 50000))
    assert remote.post("/runs", json={"message": "x"}, headers={"Host": "localhost"}).status_code == 403
    assert TestClient(app).post("/runs", json={"message": "x"}).status_code == 202


def test_old_finished_runs_are_evicted():
    svc = RunService(background=False, allow_echo=True, max_runs=2)
    ids = [svc.start_run("x", dev_identity()) for _ in range(3)]
    assert svc.get_run(ids[0]) is None and svc.bus.history(ids[0]) == []
    assert all(svc.get_run(i) is not None for i in ids[1:])


def test_running_runs_are_not_evicted_and_pool_limits_concurrency():
    gate, active, peak = threading.Event(), [0], [0]
    lock = threading.Lock()

    class Blocking:
        def run(self, message, *, identity, run_id, tracer, inputs):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            gate.wait(5)
            with lock:
                active[0] -= 1
            return LoopResult(run_id=run_id, stop_reason=StopReason.DONE, answer="ok", steps=1, usage=Usage())

    svc = RunService(Blocking(), max_runs=1, max_workers=2)
    ids = [svc.start_run("x", dev_identity()) for _ in range(4)]
    assert all(svc.get_run(i) is not None for i in ids)  # đang chạy/xếp hàng thì không bị bỏ
    gate.set()
    svc.close()
    assert peak[0] <= 2


def test_only_owner_or_admin_can_view_run():
    users = {
        "emp_017": dev_identity(),
        "emp_005": dev_identity(user_id="emp_005"),
        "emp_001": dev_identity(user_id="emp_001", role="director"),
    }
    app = create_app(
        RunService(background=False, allow_echo=True),
        identity_provider=lambda r: users[r.headers["x-user"]],
    )
    client = TestClient(app)
    run_id = client.post("/runs", json={"message": "x"}, headers={"x-user": "emp_017"}).json()["run_id"]
    for path in (f"/runs/{run_id}", f"/runs/{run_id}/events"):
        assert client.get(path, headers={"x-user": "emp_017"}).status_code == 200
        assert client.get(path, headers={"x-user": "emp_005"}).status_code == 404
        assert client.get(path, headers={"x-user": "emp_001"}).status_code == 200


def test_sse_payload_is_redacted_but_run_result_is_not():
    class Leaky:
        def run(self, message, *, identity, run_id, tracer, inputs):
            tracer.span(kind="tool", name="get_employee", output={"name": "An", "salary": 9_000_000})
            return {"run_id": run_id, "status": "done", "output": {"salary": 9_000_000}, "error": None}

    client = TestClient(create_app(RunService(Leaky(), background=False), dev=True))
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    with client.stream("GET", f"/runs/{run_id}/events") as s:
        events = parse_sse(s.read().decode("utf-8"))
    assert events[1]["data"]["output"] == {"name": "An", "salary": "***"}
    assert events[-1]["data"]["output"]["salary"] == "***"
    assert client.get(f"/runs/{run_id}").json()["result"]["output"]["salary"] == 9_000_000


def test_last_event_id_resumes_after_that_event():
    client = TestClient(create_app(RunService(background=False, allow_echo=True), dev=True))
    run_id = client.post("/runs", json={"message": "x"}).json()["run_id"]
    with client.stream("GET", f"/runs/{run_id}/events", headers={"Last-Event-ID": "1"}) as s:
        events = parse_sse(s.read().decode("utf-8"))
    assert events[0]["id"] == 2 and events[-1]["event"] == "run_finished"


def test_evicting_run_ends_open_stream_without_error():
    svc = RunService(background=False, allow_echo=True)
    run_id = "run_open"
    svc.bus.open(run_id)  # run chưa đóng: người nghe đang chờ sự kiện mới
    batches = svc.events(run_id, timeout=5)
    done = threading.Event()

    def listen():
        list(batches)
        done.set()

    threading.Thread(target=listen, daemon=True).start()
    svc.bus.drop(run_id)
    assert done.wait(2)


def test_monitor_page_streams_run_and_avoids_innerhtml(client: TestClient):
    r = client.get("/monitor")
    assert r.status_code == 200
    assert "EventSource" in r.text and "/runs/" in r.text
    assert "innerHTML" not in r.text


def test_monitor_page_listens_to_events_the_server_emits(client: TestClient):
    page = client.get("/monitor").text
    run_id = client.post("/runs", json={"message": "Xin chào"}).json()["run_id"]
    events = parse_sse(client.get(f"/runs/{run_id}/events").text)
    emitted = {e["event"] for e in events} - {"run_started"}
    assert emitted and all(f'addEventListener("{name}"' in page for name in emitted)
    # trang đọc payload qua phong bì `.data` của RunEvent
    assert all("data" in e for e in events) and "parsed.data" in page
