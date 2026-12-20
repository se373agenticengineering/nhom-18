"""Tra cứu audit (#61): lọc theo người dùng, ngày giờ Việt Nam, run_id; API chỉ cho admin/director."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from opsagent.api.app import create_app
from opsagent.api.audit_routes import audit_router
from opsagent.policy import audit

FIXTURES = Path(__file__).resolve().parents[2] / "data/hr"


def _write(path: Path, ts: str, user_id: str, run_id: str, decision: str = "allow") -> None:
    """Ghi qua `audit.append` rồi chỉnh `ts` và tính lại hash để giữ chuỗi hợp lệ."""
    audit.append(
        run_id=run_id,
        user_id=user_id,
        agent="hr",
        tool="hr_mcp.get_payroll",
        resource="hr.payroll",
        action="read",
        decision=decision,
        reason="rule:hr-payroll-read" if decision == "allow" else "default_deny",
        path=path,
    )


def _retime(path: Path, stamps: list[str]) -> None:
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    prev = audit.GENESIS_HASH
    for row, ts in zip(rows, stamps, strict=True):
        row["ts"], row["prev_hash"] = ts, prev
        row["hash"] = prev = audit.compute_hash(row)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (path.with_name(path.name + ".head")).write_text(json.dumps({"lines": len(rows), "hash": prev}), encoding="utf-8")


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "audit.jsonl"
    data = [
        # 23:30 ngày 09/11 giờ VN = 16:30 UTC 09/11 → thuộc ngày 09
        ("2026-11-09T16:30:00+00:00", "emp_017", "run_a", "deny"),
        # 00:10 ngày 10/11 giờ VN = 17:10 UTC 09/11 → thuộc ngày 10 dù ngày UTC là 09
        ("2026-11-09T17:10:00+00:00", "emp_017", "run_b", "deny"),
        ("2026-11-10T03:00:00+00:00", "emp_017", "run_b", "allow"),
        ("2026-11-10T04:00:00+00:00", "emp_001", "run_c", "allow"),
        # 23:59 ngày 10/11 giờ VN
        ("2026-11-10T16:59:59+00:00", "emp_017", "run_d", "allow"),
        # 00:00 ngày 11/11 giờ VN, không thuộc ngày 10
        ("2026-11-10T17:00:00+00:00", "emp_017", "run_e", "allow"),
    ]
    for ts, user, run, decision in data:
        _write(path, ts, user, run, decision)
    _retime(path, [d[0] for d in data])
    assert audit.verify(path).ok
    return path


def test_day_range_uses_vietnam_time():
    start, end = audit.day_range("2026-11-10")
    assert start == datetime(2026, 11, 9, 17, tzinfo=UTC)
    assert end == datetime(2026, 11, 10, 17, tzinfo=UTC)


def test_one_user_one_day(log):
    """AC #61: audit của 1 người dùng trong 1 ngày (giờ Việt Nam)."""
    start, end = audit.day_range("2026-11-10")
    rows = audit.query(user_id="emp_017", start=start, end=end, path=log)
    assert [r["run_id"] for r in rows] == ["run_b", "run_b", "run_d"]
    assert all(r["user_id"] == "emp_017" for r in rows)


def test_filters_by_run_id_and_decision(log):
    assert [r["decision"] for r in audit.query(run_id="run_b", path=log)] == ["deny", "allow"]
    assert len(audit.query(user_id="emp_017", decision="deny", path=log)) == 2
    assert audit.query(user_id="emp_999", path=log) == []


def test_naive_datetime_is_vietnam_time(log):
    rows = audit.query(start="2026-11-10T00:00:00", end="2026-11-10T01:00:00", path=log)
    assert [r["run_id"] for r in rows] == ["run_b"]


def test_limit_and_missing_file(log, tmp_path):
    assert len(audit.query(user_id="emp_017", limit=2, path=log)) == 2
    everything = audit.query(path=log)
    assert audit.query(limit=2, newest_first=True, path=log) == everything[::-1][:2]
    assert audit.query(path=tmp_path / "none.jsonl") == []
    with pytest.raises(ValueError):
        audit.query(decision="maybe", path=log)


def test_query_is_read_only(log):
    before = log.read_bytes()
    audit.query(user_id="emp_017", path=log)
    assert log.read_bytes() == before


def _client(monkeypatch, log, identity):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(log.parent))
    app = FastAPI()

    def provider(request: Request):
        return identity

    app.include_router(audit_router(provider))
    return TestClient(app)


DIRECTOR = {"user_id": "emp_001", "department": "ops", "role": "director"}
KHO_STAFF = {"user_id": "emp_017", "department": "ops", "role": "staff"}


def test_api_one_user_one_day(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    res = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10"})
    assert res.status_code == 200
    body = res.json()
    assert [r["run_id"] for r in body["records"]] == ["run_d", "run_b", "run_b"]  # mới nhất trước
    assert body["count"] == 3
    assert body["chain"]["ok"] is True  # bản ghi audit của chính lần tra cứu được nối đúng chuỗi


def test_api_marks_runs_without_trace(monkeypatch, log, tmp_path):
    monkeypatch.setenv("OPSAGENT_TRACE_DIR", str(tmp_path / "tr"))
    (tmp_path / "tr" / "2026-11-10").mkdir(parents=True)
    (tmp_path / "tr" / "2026-11-10" / "run_c.jsonl").write_text("", encoding="utf-8")
    client = _client(monkeypatch, log, DIRECTOR)
    body = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10"}).json()
    assert {r["has_trace"] for r in body["records"]} == {False}
    assert client.get("/api/audit", params={"run_id": "run_c"}).json()["records"][0]["has_trace"] is True


def test_api_by_run_id(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    body = client.get("/api/audit", params={"run_id": "run_c"}).json()
    assert [r["user_id"] for r in body["records"]] == ["emp_001"]


def test_api_denies_staff_and_logs_the_attempt(monkeypatch, log):
    client = _client(monkeypatch, log, KHO_STAFF)
    res = client.get("/api/audit", params={"user_id": "emp_001", "date": "2026-11-10"})
    assert res.status_code == 403
    assert "default_deny" in res.json()["detail"]
    assert "records" not in res.json()
    last = audit.query(user_id="emp_017", path=log)[-1]
    assert (last["tool"], last["decision"], last["resource"]) == ("api:audit_query", "deny", "audit.log")


def test_api_every_query_is_audited(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    body = client.get("/api/audit", params={"run_id": "run_a"}).json()
    own = audit.query(run_id=body["query_run_id"], path=log)
    assert [(r["user_id"], r["decision"], r["reason"]) for r in own] == [("emp_001", "allow", "rule:audit-log-read")]


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"date": "2026-11-10", "from": "2026-11-10T00:00:00+07:00"},
        {"from": "2026-11-10T00:00:00+07:00", "to": "2026-11-09T00:00:00+07:00"},
        {"from": "2026-01-01T00:00:00+07:00", "to": "2026-11-09T00:00:00+07:00"},
        {"user_id": "emp_017", "decision": "maybe"},
        {"user_id": "emp_017", "limit": 0},
    ],
)
def test_api_rejects_bad_filters(monkeypatch, log, params):
    assert _client(monkeypatch, log, DIRECTOR).get("/api/audit", params=params).status_code == 422


def test_api_has_no_write_routes(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)("/api/audit").status_code == 405


class _Workflow:
    def __init__(self, *_):
        pass

    def close(self):
        pass


def test_demo_app_mounts_audit_route_behind_login(monkeypatch, tmp_path, log):
    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(log.parent))
    app = create_app(tmp_path, FIXTURES, workflow_factory=_Workflow)
    with TestClient(app) as client:
        assert client.get("/api/audit", params={"run_id": "run_a"}).status_code == 401
        assert client.post("/api/login", json={"code": "giamdoc"}).status_code == 200
        body = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10"}).json()
        assert body["count"] == 3


def test_api_truncated_only_when_more_rows_exist(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    exact = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10", "limit": 3}).json()
    assert (exact["count"], exact["truncated"]) == (3, False)
    more = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10", "limit": 2}).json()
    assert (more["count"], more["truncated"]) == (2, True)


def test_api_range_limit_is_exact(monkeypatch, log):
    client = _client(monkeypatch, log, DIRECTOR)
    ok = {"user_id": "emp_017", "from": "2026-10-01T00:00:00+07:00", "to": "2026-11-01T00:00:00+07:00"}
    assert client.get("/api/audit", params=ok).status_code == 200  # đúng 31 ngày
    over = {**ok, "to": "2026-11-01T00:00:01+07:00"}
    assert client.get("/api/audit", params=over).status_code == 422


def test_runs_app_mounts_audit_only_with_identity_provider(monkeypatch, log):
    from opsagent.api import runs_app
    from opsagent.core.schemas import Identity
    from opsagent.service import RunService

    monkeypatch.setenv("OPSAGENT_AUDIT_DIR", str(log.parent))
    # Kiểm route thay vì mã HTTP: middleware local_only có thể trả 403 trước khi định tuyến tuỳ bản Starlette.
    dev_app = runs_app.create_app(dev=True)
    assert "/api/audit" not in {getattr(r, "path", None) for r in dev_app.routes}

    director = Identity(
        user_id="emp_001", department="ops", role="director", branch="hq", channel="web", channel_user_id="s1"
    )
    app = runs_app.create_app(RunService(allow_echo=True), identity_provider=lambda request: director)
    with TestClient(app) as client:
        body = client.get("/api/audit", params={"user_id": "emp_017", "date": "2026-11-10"}).json()
        assert body["count"] == 3
