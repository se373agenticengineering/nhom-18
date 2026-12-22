"""Kiểm luồng giao nhận, tồn kho, phân quyền và duyệt sau (#188)."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from opsagent.api.approvals import ApprovalService, ApprovalServiceError
from opsagent.core.schemas import Identity
from opsagent.mcp.inventory_mcp import InventoryTools
from opsagent.policy.engine import PolicyEngine
from opsagent.stock_transfers import StockTransfers, TransferError
from scripts.seed import seed

SKU = "milk_dongxanh_1l"


def identity(uid="emp_011", role="manager", branch="q1", department="ops"):
    return Identity(user_id=uid, role=role, branch=branch, department=department, channel="web", channel_user_id=uid)


MANAGER = identity()
WAREHOUSE = identity("emp_010", "staff", "kho_go_vap")
DRIVER = identity("emp_driver_001", "driver", "kho_go_vap")
APPROVER = identity("emp_009", "manager", "kho_go_vap")


@pytest.fixture
def system(tmp_path):
    seed(output=tmp_path)
    with closing(sqlite3.connect(tmp_path / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=200 WHERE sku=? AND branch='kho_go_vap'", (SKU,))
        conn.execute("UPDATE stocks SET quantity=50 WHERE sku=? AND branch='q1'", (SKU,))
        conn.execute("UPDATE items SET min_stock_level=20 WHERE sku=?", (SKU,))
        conn.commit()
    return StockTransfers(tmp_path, audit_path=tmp_path / "audit.jsonl")


def stock(system, branch):
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        return conn.execute("SELECT quantity FROM stocks WHERE sku=? AND branch=?", (SKU, branch)).fetchone()[0]


def set_stock(system, branch, qty):
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        conn.execute("UPDATE stocks SET quantity=? WHERE sku=? AND branch=?", (qty, SKU, branch))
        conn.commit()


def decide(system, row, decision="approved", who=APPROVER):
    return ApprovalService(approvals_db=system.data_dir / "approvals.db", audit_path=system.audit_path).decide(
        who, row["approval_id"], decision
    )


def handover(system, row):
    return system.transition(WAREHOUSE, row["request_id"], "handover", driver_user_id=DRIVER.user_id)


def test_normal_flow_and_repeated_clicks(system):
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    assert row["status"] == "pending_approval"
    with pytest.raises(TransferError):
        handover(system, row)
    decide(system, row)
    assigned = handover(system, row)
    assert (stock(system, "kho_go_vap"), stock(system, "q1")) == (200, 50)
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])
    assert stock(system, "kho_go_vap") == 180
    system.transition(DRIVER, row["request_id"], "deliver")
    system.transition(MANAGER, row["request_id"], "receive", quantity=20)
    system.transition(MANAGER, row["request_id"], "receive", quantity=20)
    assert stock(system, "q1") == 70
    new = system.create(MANAGER, "run2", SKU, "q1", 20)
    assert new["request_id"] != row["request_id"]


@pytest.mark.parametrize("qty,requested,emergency", [(10, 20, True), (11, 20, False), (10, 21, False)])
def test_server_emergency_threshold(system, qty, requested, emergency):
    set_stock(system, "q1", qty)
    row = system.create(MANAGER, "run", SKU, "q1", requested)
    assert bool(row["emergency"]) is emergency
    assert row["status"] == ("ready" if emergency else "pending_approval")


def test_emergency_one_open_and_rejection_before_pickup(system):
    set_stock(system, "q1", 10)
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    with pytest.raises(TransferError):
        system.create(MANAGER, "run2", SKU, "q1", 10)
    handover(system, row)
    decide(system, row, "rejected")
    with pytest.raises(TransferError):
        system.transition(DRIVER, row["request_id"], "pickup")
    assert stock(system, "kho_go_vap") == 200


@pytest.mark.parametrize("when", ["in_transit", "delivered", "received"])
def test_emergency_reject_after_pickup_continues_without_reversing(system, when):
    set_stock(system, "q1", 10)
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    assigned = handover(system, row)
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])
    if when in {"delivered", "received"}:
        system.transition(DRIVER, row["request_id"], "deliver")
    if when == "received":
        system.transition(MANAGER, row["request_id"], "receive", quantity=20)
    decide(system, row, "rejected")
    result = system.list(MANAGER)[0]
    assert result["status"] == when and result["needs_explanation"] == 1
    assert stock(system, "kho_go_vap") == 180
    if when == "in_transit":
        system.transition(DRIVER, row["request_id"], "deliver")
    if when != "received":
        system.transition(MANAGER, row["request_id"], "receive", quantity=20)
    assert stock(system, "q1") == 30


def test_short_delivery_and_reset(system):
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    decide(system, row)
    assigned = handover(system, row)
    system.transition(DRIVER, row["request_id"], "reset", reason="Thiếu hàng", assignment_id=assigned["assignment_id"])
    assert stock(system, "kho_go_vap") == 200
    reassigned = handover(system, row)
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=reassigned["assignment_id"])
    system.transition(DRIVER, row["request_id"], "deliver")
    with pytest.raises(TransferError):
        system.transition(MANAGER, row["request_id"], "receive", quantity=18)
    system.transition(MANAGER, row["request_id"], "receive", quantity=18, reason="Vỡ 2 hộp")
    assert stock(system, "q1") == 68


@pytest.mark.parametrize("who", [WAREHOUSE, DRIVER, identity("other", "manager", "q3"), identity("staff", "staff")])
def test_only_own_shop_manager_can_create(system, who):
    with pytest.raises(TransferError, match="quản lý quán"):
        system.create(who, "run", SKU, "q1", 20)


def test_actor_permissions_and_driver_visibility(system):
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    decide(system, row)
    handover(system, row)
    assert len(system.list(DRIVER)) == 1
    assert system.list(identity("other", "driver", "kho_go_vap")) == []
    for who, action in [
        (WAREHOUSE, "pickup"),
        (MANAGER, "deliver"),
        (DRIVER, "receive"),
        (identity("other", "driver", "kho_go_vap"), "pickup"),
        (identity("other", "manager", "q3"), "receive"),
    ]:
        with pytest.raises(TransferError) as err:
            system.transition(who, row["request_id"], action, quantity=20)
        assert err.value.code == "policy_denied"
    tools = InventoryTools(system.data_dir)
    for tool in ["get_stock", "list_below_min", "create_stock_request"]:
        assert tools.call(tool, DRIVER, sku=SKU, branch="q1", quantity=20)["error"]["code"] == "policy_denied"
    policy = PolicyEngine()
    for resource in ["ops.inventory", "sales.report", "sales.crm", "hr.payroll", "finance.invoice"]:
        assert not policy.check(DRIVER, resource, "read").allowed


def test_self_approval_denied(system):
    row = system.create(MANAGER, "run", SKU, "q1", 20)
    with closing(sqlite3.connect(system.data_dir / "approvals.db")) as conn:
        conn.execute(
            "UPDATE approvals SET approver_user_id=? WHERE approval_id=?", (MANAGER.user_id, row["approval_id"])
        )
        conn.commit()
    with pytest.raises(ApprovalServiceError) as err:
        decide(system, row, who=MANAGER)
    assert err.value.code == "policy_denied"


def test_reservations_concurrent_handover_and_no_negative_stock(system):
    rows = [system.create(MANAGER, "r", SKU, "q1", q) for q in [20, 21]]
    for row in rows:
        decide(system, row)
    set_stock(system, "kho_go_vap", 25)  # tồn giảm sau khi đã duyệt (ví dụ kiểm kê), chỉ một chuyến bàn giao được

    def attempt(row):
        try:
            return handover(system, row)
        except TransferError:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, rows))
    assert sum(r is not None for r in results) == 1
    chosen = next(r for r in results if r)
    with ThreadPoolExecutor(2) as pool:
        list(
            pool.map(
                lambda _: system.transition(
                    DRIVER, chosen["request_id"], "pickup", assignment_id=chosen["assignment_id"]
                ),
                range(2),
            )
        )
    assert stock(system, "kho_go_vap") == 25 - chosen["quantity"]


def test_legacy_stuck_request_reconciles(system):
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    with closing(sqlite3.connect(system.data_dir / "approvals.db")) as conn:
        conn.execute("UPDATE approvals SET status='approved' WHERE approval_id=?", (row["approval_id"],))
        conn.commit()
    new = system.create(MANAGER, "new", SKU, "q1", 20)
    assert new["request_id"] != row["request_id"]
    assert system.list(MANAGER)[0]["approval_status"] == "approved"


def test_approval_inventory_failure_rolls_back_both_files(system):
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        conn.execute(
            "CREATE TRIGGER fail_decision BEFORE UPDATE ON stock_requests BEGIN SELECT RAISE(ABORT,'injected'); END"
        )
        conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        decide(system, row)
    with closing(sqlite3.connect(system.data_dir / "approvals.db")) as conn:
        assert (
            conn.execute("SELECT status FROM approvals WHERE approval_id=?", (row["approval_id"],)).fetchone()[0]
            == "pending_approval"
        )


def test_forged_emergency_does_not_bypass_approval(system):
    result = InventoryTools(system.data_dir).call(
        "create_stock_request", MANAGER, sku=SKU, branch="q1", quantity=20, emergency=True
    )
    assert result["status"] == "pending_approval" and not result["emergency"]


def test_emergency_still_requires_assistant_draft(system):
    from opsagent.api.demo_agent import _confirm_writes
    from opsagent.core.schemas import Subtask

    set_stock(system, "q1", 10)
    calls = []
    handlers = _confirm_writes({"ops": lambda *args: calls.append(args)}, system.data_dir)
    result = handlers["ops"](
        Subtask(
            id="t", department="ops", action="create_stock_request", inputs={"sku": SKU, "qty": 20, "emergency": True}
        ),
        MANAGER,
    )
    assert result.status == "needs_confirmation" and not calls
    assert system.list(MANAGER) == []


def test_upgrade_existing_seeded_database_twice(system):
    from scripts.upgrade_stock_transfers import upgrade

    upgrade(system.data_dir)
    upgrade(system.data_dir)
    assert system.drivers(WAREHOUSE)[0]["employee_id"] == DRIVER.user_id


def test_http_transfer_steps_and_identity_injection(system):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from opsagent.api.transfer_routes import transfer_router

    current = {"identity": MANAGER.model_dump()}
    app = FastAPI()
    app.include_router(transfer_router(lambda: current, system.data_dir))
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    with TestClient(app) as client:
        current["identity"] = WAREHOUSE.model_dump()
        assert (
            client.post(
                f"/api/transfers/{row['request_id']}/step",
                json={"action": "handover", "driver_user_id": DRIVER.user_id},
            ).status_code
            == 200
        )
        assert client.post(f"/api/transfers/{row['request_id']}/step", json={"action": "pickup"}).status_code == 403
        current["identity"] = DRIVER.model_dump()
        assert len(client.get("/api/transfers").json()["items"]) == 1
        assert client.get("/api/transfers/drivers").status_code == 403
        assert (
            client.post(
                f"/api/transfers/{row['request_id']}/step", json={"action": "pickup", "identity": MANAGER.model_dump()}
            ).status_code
            == 422
        )
        assigned = client.get("/api/transfers").json()["items"][0]
        assert (
            client.post(
                f"/api/transfers/{row['request_id']}/step",
                json={"action": "pickup", "assignment_id": assigned["assignment_id"]},
            ).status_code
            == 200
        )


def test_migration_preserves_legacy_rows_and_reconciles_decisions(system):
    from scripts.company_schema import SCHEMA
    from scripts.upgrade_stock_transfers import upgrade

    row = system.create(MANAGER, "r", SKU, "q1", 20)
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        conn.execute("ALTER TABLE stock_requests RENAME TO stock_requests_old")
        conn.execute(
            "CREATE TABLE stock_requests (request_id TEXT PRIMARY KEY,sku TEXT,branch TEXT,quantity INTEGER,"
            "status TEXT,approval_id TEXT,created_by TEXT,created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO stock_requests SELECT request_id,sku,branch,quantity,status,approval_id,created_by,"
            "created_at FROM stock_requests_old"
        )
        conn.execute("DROP TABLE stock_requests_old")
        conn.commit()
    with closing(sqlite3.connect(system.data_dir / "hr.db")) as conn:
        conn.execute("DELETE FROM employees WHERE role='driver'")
        conn.execute("ALTER TABLE employees RENAME TO employees_old")
        conn.execute(SCHEMA["employees"].replace(",'driver'", ""))
        conn.execute("INSERT INTO employees SELECT * FROM employees_old")
        conn.execute("DROP TABLE employees_old")
        conn.commit()
    with closing(sqlite3.connect(system.data_dir / "approvals.db")) as conn:
        conn.execute("UPDATE approvals SET status='approved' WHERE approval_id=?", (row["approval_id"],))
        conn.commit()
    upgrade(system.data_dir)
    result = system.list(MANAGER)[0]
    assert result["request_id"] == row["request_id"] and result["status"] == "ready"
    assert stock(system, "kho_go_vap") == 200
    assert system.drivers(WAREHOUSE)[0]["employee_id"] == DRIVER.user_id


def test_stale_reset_cannot_cancel_reassignment(system):
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    first = handover(system, row)
    system.transition(WAREHOUSE, row["request_id"], "reset", reason="đổi xe", assignment_id=first["assignment_id"])
    second = handover(system, row)
    assert second["assignment_id"] != first["assignment_id"]
    with pytest.raises(TransferError):
        system.transition(WAREHOUSE, row["request_id"], "reset", reason="cũ", assignment_id=first["assignment_id"])
    assert system.list(MANAGER)[0]["assignment_id"] == second["assignment_id"]


def test_audit_failure_does_not_report_failed_pickup(system, monkeypatch):
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    assigned = handover(system, row)

    def broken(*args, **kwargs):
        raise OSError("audit unavailable")

    monkeypatch.setattr("opsagent.stock_transfers.audit.append", broken)
    assert (
        system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])["status"]
        == "in_transit"
    )
    assert system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])["idempotent"]
    assert stock(system, "kho_go_vap") == 180
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        assert conn.execute("SELECT count(*) FROM stock_transfer_events WHERE action='pickup'").fetchone()[0] == 1


def test_audit_outbox_retries_without_duplicates(system, monkeypatch):
    import json

    from opsagent.policy import audit

    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    assigned = handover(system, row)
    original = audit.append

    def broken(*args, **kwargs):
        raise OSError("audit unavailable")

    monkeypatch.setattr(audit, "append", broken)
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        assert conn.execute("SELECT audit_synced FROM stock_transfer_events WHERE action='pickup'").fetchone()[0] == 0
    monkeypatch.setattr(audit, "append", original)
    system.transition(DRIVER, row["request_id"], "pickup", assignment_id=assigned["assignment_id"])
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        event_id, synced = conn.execute(
            "SELECT event_id,audit_synced FROM stock_transfer_events WHERE action='pickup'"
        ).fetchone()
        assert synced == 1
        conn.execute("UPDATE stock_transfer_events SET audit_synced=0 WHERE event_id=?", (event_id,))
        conn.commit()
    system.list(MANAGER)
    records = [json.loads(line) for line in system.audit_path.read_text(encoding="utf-8").splitlines()]
    assert sum(record.get("event_id") == event_id for record in records) == 1


def test_migrate_backfills_assignment_id_once_and_preserves_on_rerun(system):
    from opsagent.stock_transfers import migrate

    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    handover(system, row)
    with closing(sqlite3.connect(system.data_dir / "inventory.db")) as conn:
        conn.execute("UPDATE stock_requests SET assignment_id=NULL WHERE request_id=?", (row["request_id"],))
        migrate(conn)
        first = conn.execute(
            "SELECT assignment_id FROM stock_requests WHERE request_id=?", (row["request_id"],)
        ).fetchone()[0]
        assert first
        migrate(conn)
        second = conn.execute(
            "SELECT assignment_id FROM stock_requests WHERE request_id=?", (row["request_id"],)
        ).fetchone()[0]
        assert second == first


def test_stale_pickup_after_reset_and_reassign_same_driver_is_rejected(system):
    row = system.create(MANAGER, "r", SKU, "q1", 20)
    decide(system, row)
    first = handover(system, row)
    system.transition(WAREHOUSE, row["request_id"], "reset", reason="Đổi lượt", assignment_id=first["assignment_id"])
    second = handover(system, row)
    assert second["assignment_id"] != first["assignment_id"]
    with pytest.raises(TransferError, match="Lần phân công đã thay đổi"):
        system.transition(DRIVER, row["request_id"], "pickup", assignment_id=first["assignment_id"])
    assert stock(system, "kho_go_vap") == 200


def test_approval_reserves_stock_for_approved_but_undelivered_requests(system):
    """T6: kho còn 150, hai quán cùng xin 150 thì phiếu thứ hai bị chặn ngay lúc duyệt."""
    set_stock(system, "kho_go_vap", 150)
    first = system.create(MANAGER, "r1", SKU, "q1", 150)
    second = system.create(identity("emp_016", "manager", "q3"), "r2", SKU, "q3", 150)
    decide(system, first)
    with pytest.raises(ApprovalServiceError, match="khả dụng"):
        decide(system, second)
    with closing(sqlite3.connect(system.data_dir / "approvals.db")) as conn:
        status = conn.execute("SELECT status FROM approvals WHERE approval_id=?", (second["approval_id"],)).fetchone()
    assert status[0] == "pending_approval"
    decide(system, second, "rejected")
