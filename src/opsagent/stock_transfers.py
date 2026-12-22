"""Chuyển hàng kho → quán; thao tác giao nhận chỉ dành cho người dùng trực tiếp."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

import yaml

from opsagent.core.schemas import Identity, now_vn
from opsagent.policy import audit

SOURCE = "kho_go_vap"
SHOPS = frozenset({"q1", "q3", "binh_thanh", "phu_nhuan", "thu_duc"})
COLUMNS = {
    "source_branch": "TEXT NOT NULL DEFAULT 'kho_go_vap'",
    "approval_status": "TEXT NOT NULL DEFAULT 'pending_approval'",
    "emergency": "INTEGER NOT NULL DEFAULT 0",
    "needs_explanation": "INTEGER NOT NULL DEFAULT 0",
    "warehouse_user_id": "TEXT",
    "driver_user_id": "TEXT",
    "assignment_id": "TEXT",
    "received_quantity": "INTEGER",
    "discrepancy_reason": "TEXT",
    "handed_over_at": "TEXT",
    "picked_up_at": "TEXT",
    "delivered_at": "TEXT",
    "received_at": "TEXT",
    "received_by": "TEXT",
    "reset_by": "TEXT",
    "reset_at": "TEXT",
    "reset_reason": "TEXT",
}


class TransferError(ValueError):
    def __init__(self, message, code="validation_failed"):
        super().__init__(message)
        self.code = code


def migrate(conn, schema="main"):
    """Nâng cấp cộng thêm cột; có thể chạy lại trên DB đã seed."""
    if schema not in {"main", "inv_db"}:
        raise ValueError("Invalid schema")
    columns = {r[1] for r in conn.execute(f"PRAGMA {schema}.table_info(stock_requests)")}
    if not columns:
        raise TransferError("Thiếu bảng yêu cầu chuyển hàng.")
    for name, ddl in COLUMNS.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE {schema}.stock_requests ADD COLUMN {name} {ddl}")
    rows = conn.execute(
        f"SELECT request_id FROM {schema}.stock_requests "
        "WHERE status='handed_over' AND (assignment_id IS NULL OR assignment_id='')"
    ).fetchall()
    for (request_id,) in rows:
        conn.execute(
            f"UPDATE {schema}.stock_requests SET assignment_id=? WHERE request_id=?",
            (uuid.uuid4().hex, request_id),
        )
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {schema}.stock_transfer_events "
        "(event_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, action TEXT NOT NULL, "
        "user_id TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL)"
    )
    event_columns = {r[1] for r in conn.execute(f"PRAGMA {schema}.table_info(stock_transfer_events)")}
    if "audit_synced" not in event_columns:
        conn.execute(f"ALTER TABLE {schema}.stock_transfer_events ADD COLUMN audit_synced INTEGER NOT NULL DEFAULT 0")


def apply_decision(conn, approval_id, decision, user_id, schema="main"):
    """Cùng transaction với approvals, không đổi tồn kho khi duyệt."""
    if schema not in {"main", "inv_db"}:
        raise ValueError("Invalid schema")
    table = f"{schema}.stock_requests"
    row = conn.execute(f"SELECT * FROM {table} WHERE approval_id=?", (approval_id,)).fetchone()
    if row is None:
        raise TransferError("Không tìm thấy yêu cầu chuyển hàng.", "not_found")
    row = dict(row)
    status = row["status"]
    explanation = row["needs_explanation"]
    if decision == "approved" and status == "pending_approval":
        # T6: hàng đã duyệt nhưng chưa xuất kho (ready, handed_over) đã được giữ chỗ; báo thiếu ngay cho người duyệt.
        reserved = conn.execute(
            f"SELECT COALESCE(SUM(quantity),0) FROM {table} WHERE sku=? AND source_branch=? "
            "AND status IN ('ready','handed_over') AND request_id<>?",
            (row["sku"], row["source_branch"], row["request_id"]),
        ).fetchone()[0]
        stock = conn.execute(
            f"SELECT quantity FROM {schema}.stocks WHERE sku=? AND branch=?", (row["sku"], row["source_branch"])
        ).fetchone()
        available = (stock[0] if stock else 0) - reserved
        if available < row["quantity"]:
            raise TransferError(
                f"Kho chỉ còn {max(available, 0)} khả dụng sau khi giữ hàng cho các phiếu đã duyệt, "
                f"không đủ {row['quantity']} theo yêu cầu. Hãy từ chối hoặc chờ nhập thêm hàng."
            )
        status = "ready"
    if decision == "rejected":
        if status in {"pending_approval", "ready", "handed_over"}:
            status = "rejected"
        elif status in {"in_transit", "delivered", "received"}:
            explanation = 1
    conn.execute(
        f"UPDATE {table} SET status=?, approval_status=?, needs_explanation=? WHERE approval_id=?",
        (status, decision, explanation, approval_id),
    )
    record_event(conn, {**row, "status": status}, "approval_" + decision, user_id, schema=schema)


def record_event(conn, row, action, user_id, *, schema="main", **details):
    payload = {k: row.get(k) for k in ("request_id", "sku", "quantity", "source_branch", "branch", "status")}
    payload.update(details)
    conn.execute(
        f"INSERT INTO {schema}.stock_transfer_events "
        "(event_id,request_id,action,user_id,created_at,payload_json) VALUES (?,?,?,?,?,?)",
        (uuid.uuid4().hex, row["request_id"], action, user_id, now_vn().isoformat(), json.dumps(payload)),
    )
    return payload


class StockTransfers:
    def __init__(self, data_dir, *, audit_path=None, policy_path=None):
        self.data_dir = Path(data_dir)
        self.audit_path = audit_path
        policy_path = policy_path or Path(__file__).resolve().parents[2] / "config/policy.yaml"
        cfg = yaml.safe_load(Path(policy_path).read_text(encoding="utf-8"))
        self.threshold = float(cfg["stock_transfers"]["emergency_threshold_ratio"])
        if not 0 < self.threshold <= 1:
            raise ValueError("Invalid emergency threshold")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.data_dir / "inventory.db", timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("ATTACH DATABASE ? AS apr_db", (str(self.data_dir / "approvals.db"),))
            # Rollback journal cho phép SQLite dùng super-journal để commit hai tệp nguyên tử.
            for schema in ("main", "apr_db"):
                if conn.execute(f"PRAGMA {schema}.journal_mode=DELETE").fetchone()[0] != "delete":
                    raise TransferError("Kho dữ liệu cần rollback journal để ghi nguyên tử.")
            conn.execute("BEGIN IMMEDIATE")
            try:
                migrate(conn)
                # Sửa phiếu cũ bị kẹt, dựa trên quyết định đã lưu.
                rows = conn.execute(
                    "SELECT s.approval_id,a.status FROM stock_requests s JOIN apr_db.approvals a "
                    "ON s.approval_id=a.approval_id WHERE s.approval_status='pending_approval' "
                    "AND a.status IN ('approved','rejected')"
                ).fetchall()
                for row in rows:
                    apply_decision(conn, row["approval_id"], row["status"], "migration")
                yield conn
                conn.commit()
                self.flush_audit(conn)
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def warehouse(ident):
        return ident.department == "ops" and ident.branch == SOURCE and ident.role in {"staff", "manager"}

    @staticmethod
    def manager(ident, branch):
        return ident.department == "ops" and ident.role == "manager" and ident.branch == branch and branch in SHOPS

    @staticmethod
    def integer(value, *, zero=False):
        if isinstance(value, bool) or not isinstance(value, int) or value < (0 if zero else 1):
            raise TransferError("Số lượng phải là số nguyên hợp lệ.")
        return value

    def _employee(self, user_id):
        with closing(sqlite3.connect(self.data_dir / "hr.db")) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                "SELECT * FROM employees WHERE employee_id=? AND status='active'", (user_id,)
            ).fetchone()

    def drivers(self, ident):
        if not self.warehouse(ident):
            raise TransferError("Chỉ nhân viên kho được chọn tài xế.", "policy_denied")
        with closing(sqlite3.connect(self.data_dir / "hr.db")) as conn:
            conn.row_factory = sqlite3.Row
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT employee_id,name FROM employees WHERE department='ops' AND branch=? "
                    "AND role='driver' AND status='active'",
                    (SOURCE,),
                )
            ]

    def flush_audit(self, conn):
        """Đồng bộ outbox; event_id chống ghi trùng sau khi tiến trình dừng giữa hai bước."""
        try:
            rows = conn.execute("SELECT * FROM stock_transfer_events WHERE audit_synced=0 ORDER BY rowid").fetchall()
            for row in rows:
                payload = json.loads(row["payload_json"])
                audit.append(
                    run_id=row["request_id"],
                    user_id=row["user_id"],
                    agent=None,
                    tool="stock_transfer",
                    resource="ops.transfer",
                    action=row["action"],
                    decision="allow",
                    reason=json.dumps(payload, ensure_ascii=False),
                    path=self.audit_path,
                    event_id=row["event_id"],
                )
                conn.execute("UPDATE stock_transfer_events SET audit_synced=1 WHERE event_id=?", (row["event_id"],))
                conn.commit()
        except (audit.AuditCorrupt, OSError, sqlite3.Error, ValueError):
            conn.rollback()

    def create(self, ident: Identity, run_id, sku, branch, quantity):
        if not self.manager(ident, branch):
            raise TransferError("Chỉ quản lý quán được yêu cầu chuyển hàng cho quán của mình.", "policy_denied")
        qty = self.integer(quantity)
        with self.connect() as conn:
            item = conn.execute("SELECT * FROM items WHERE sku=?", (sku,)).fetchone()
            if item is None:
                raise TransferError("Không tìm thấy mặt hàng.", "not_found")
            existing = conn.execute(
                "SELECT s.* FROM stock_requests s JOIN apr_db.approvals a ON s.approval_id=a.approval_id "
                "WHERE s.sku=? AND s.branch=? AND s.quantity=? AND s.created_by=? "
                "AND s.status='pending_approval' AND a.status='pending_approval' LIMIT 1",
                (sku, branch, qty, ident.user_id),
            ).fetchone()
            if existing:
                return {**dict(existing), "idempotent": True}
            stock = conn.execute("SELECT quantity FROM stocks WHERE sku=? AND branch=?", (sku, SOURCE)).fetchone()
            available = stock[0] if stock else 0
            if qty > available:
                raise TransferError(f"Kho Gò Vấp chỉ còn {available} {item['unit']}.")
            target = conn.execute("SELECT quantity FROM stocks WHERE sku=? AND branch=?", (sku, branch)).fetchone()
            emergency = (target[0] if target else 0) <= item["min_stock_level"] * self.threshold
            # Xin vượt giới hạn khẩn thì đi luồng duyệt trước.
            emergency = emergency and qty <= item["min_stock_level"]
            if (
                emergency
                and conn.execute(
                    "SELECT 1 FROM stock_requests WHERE sku=? AND branch=? AND emergency=1 "
                    "AND status NOT IN ('received','rejected','cancelled')",
                    (sku, branch),
                ).fetchone()
            ):
                raise TransferError("Đã có một phiếu khẩn đang mở cho mặt hàng này tại quán.")
            with closing(sqlite3.connect(self.data_dir / "hr.db")) as hr:
                approver = hr.execute(
                    "SELECT employee_id FROM employees WHERE department='ops' AND role='manager' "
                    "AND branch=? AND status='active' AND employee_id<>? ORDER BY employee_id LIMIT 1",
                    (SOURCE, ident.user_id),
                ).fetchone()
                if approver is None:
                    approver = hr.execute(
                        "SELECT employee_id FROM employees WHERE role='director' AND status='active' "
                        "AND employee_id<>? ORDER BY employee_id LIMIT 1",
                        (ident.user_id,),
                    ).fetchone()
                if approver is None:
                    raise TransferError("Không có người duyệt độc lập đang hoạt động.")
            row = dict(
                request_id="stk_" + uuid.uuid4().hex[:12],
                approval_id="apr_" + uuid.uuid4().hex[:12],
                sku=sku,
                branch=branch,
                source_branch=SOURCE,
                quantity=qty,
                emergency=int(emergency),
                status="ready" if emergency else "pending_approval",
                approval_status="pending_approval",
                created_by=ident.user_id,
                created_at=now_vn().isoformat(),
            )
            keys = list(row)
            conn.execute(
                f"INSERT INTO stock_requests ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                [row[k] for k in keys],
            )
            conn.execute(
                "INSERT INTO apr_db.approvals (approval_id,run_id,kind,title,payload_json,requested_by,"
                "approver_user_id,status,created_at) VALUES (?,?,'stock_request',?,?,?,?,'pending_approval',?)",
                (
                    row["approval_id"],
                    run_id,
                    ("Khẩn, duyệt sau — " if emergency else "")
                    + f"Yêu cầu chuyển hàng {item['name']} ({qty} {item['unit']})",
                    json.dumps(row, ensure_ascii=False),
                    ident.user_id,
                    approver[0],
                    row["created_at"],
                ),
            )
            record_event(conn, row, "create", ident.user_id)
        return {**row, "approver_user_id": approver[0]}

    def list(self, ident):
        with self.connect() as conn:
            if ident.role == "driver" and ident.department == "ops":
                clause, params = "r.driver_user_id=?", (ident.user_id,)
            elif self.warehouse(ident) or ident.role == "director":
                clause, params = "1=1", ()
            elif self.manager(ident, ident.branch):
                clause, params = "r.branch=?", (ident.branch,)
            else:
                raise TransferError("Không có quyền xem chuyến giao.", "policy_denied")
            return [
                dict(r)
                for r in conn.execute(
                    f"SELECT r.*, i.name AS item_name, i.unit AS item_unit FROM stock_requests r "
                    f"LEFT JOIN items i ON i.sku = r.sku WHERE {clause} ORDER BY r.emergency DESC, r.created_at",
                    params,
                )
            ]

    def transition(
        self, ident, request_id, action, *, driver_user_id=None, quantity=None, reason="", assignment_id=None
    ):
        if action not in {"handover", "pickup", "deliver", "receive", "reset"}:
            raise TransferError("Thao tác không hợp lệ.")
        with self.connect() as conn:
            found = conn.execute("SELECT * FROM stock_requests WHERE request_id=?", (request_id,)).fetchone()
            if found is None:
                raise TransferError("Không tìm thấy chuyến giao.", "not_found")
            row = dict(found)
            driver = ident.role == "driver" and ident.department == "ops" and ident.user_id == row["driver_user_id"]
            allowed = {
                "handover": self.warehouse(ident),
                "pickup": driver,
                "deliver": driver,
                "receive": self.manager(ident, row["branch"]),
                "reset": self.warehouse(ident) or driver,
            }
            if not allowed[action]:
                raise TransferError("Bạn không được thực hiện bước này.", "policy_denied")
            expected, target = {
                "handover": ("ready", "handed_over"),
                "pickup": ("handed_over", "in_transit"),
                "deliver": ("in_transit", "delivered"),
                "receive": ("delivered", "received"),
                "reset": ("handed_over", "ready"),
            }[action]
            # Kiểm actor trước khi trả kết quả lặp; không cho người khác bấm thay.
            completed = {"pickup": "picked_up_at", "deliver": "delivered_at", "receive": "received_at"}
            if action in completed and row[completed[action]]:
                return {**row, "idempotent": True}
            if action == "handover" and row["status"] == target and row["driver_user_id"] == driver_user_id:
                return {**row, "idempotent": True}
            if action in {"pickup", "reset"} and (not assignment_id or assignment_id != row["assignment_id"]):
                raise TransferError("Lần phân công đã thay đổi; hãy tải lại chuyến.")
            if row["status"] != expected:
                raise TransferError(f"Không thể thực hiện bước này khi chuyến ở trạng thái {row['status']}.")
            now = now_vn().isoformat()
            updates = {"status": target}
            if action == "handover":
                employee = self._employee(driver_user_id)
                if (
                    not employee
                    or employee["role"] != "driver"
                    or employee["department"] != "ops"
                    or employee["branch"] != SOURCE
                ):
                    raise TransferError("Tài xế được chọn không hợp lệ.")
                reserved = conn.execute(
                    "SELECT COALESCE(SUM(quantity),0) FROM stock_requests WHERE sku=? AND source_branch=? "
                    "AND status='handed_over' AND request_id<>?",
                    (row["sku"], row["source_branch"], request_id),
                ).fetchone()[0]
                available = conn.execute(
                    "SELECT quantity FROM stocks WHERE sku=? AND branch=?", (row["sku"], row["source_branch"])
                ).fetchone()
                if not available or available[0] - reserved < row["quantity"]:
                    raise TransferError("Kho không đủ hàng sau khi giữ hàng cho các chuyến khác.")
                updates.update(
                    driver_user_id=driver_user_id,
                    warehouse_user_id=ident.user_id,
                    handed_over_at=now,
                    assignment_id=uuid.uuid4().hex,
                )
            elif action == "pickup":
                changed = conn.execute(
                    "UPDATE stocks SET quantity=quantity-?,updated_at=? WHERE sku=? AND branch=? AND quantity>=?",
                    (row["quantity"], now, row["sku"], row["source_branch"], row["quantity"]),
                ).rowcount
                if not changed:
                    raise TransferError("Kho không đủ hàng để tài xế nhận.")
                updates["picked_up_at"] = now
            elif action == "deliver":
                updates["delivered_at"] = now
            elif action == "receive":
                actual = self.integer(quantity, zero=True)
                if actual > row["quantity"] or (actual < row["quantity"] and not reason.strip()):
                    raise TransferError("Nhận thiếu phải ghi lý do; không được nhận vượt số lượng yêu cầu.")
                conn.execute(
                    "INSERT INTO stocks (sku,branch,quantity,updated_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(sku,branch) DO UPDATE SET quantity=quantity+excluded.quantity,"
                    "updated_at=excluded.updated_at",
                    (row["sku"], row["branch"], actual, now),
                )
                updates.update(
                    received_quantity=actual, discrepancy_reason=reason, received_by=ident.user_id, received_at=now
                )
            elif action == "reset":
                if not reason.strip():
                    raise TransferError("Cần ghi lý do hàng sai/thiếu hoặc đổi tài xế.")
                updates.update(
                    driver_user_id=None,
                    assignment_id=None,
                    warehouse_user_id=None,
                    handed_over_at=None,
                    reset_by=ident.user_id,
                    reset_at=now,
                    reset_reason=reason,
                )
            conn.execute(
                f"UPDATE stock_requests SET {','.join(k + '=?' for k in updates)} WHERE request_id=?",
                [*updates.values(), request_id],
            )
            row.update(updates)
            record_event(conn, row, action, ident.user_id, reason=reason, received_quantity=quantity)
        return row
