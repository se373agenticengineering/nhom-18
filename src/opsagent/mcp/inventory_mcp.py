"""inventory_mcp: MCP server cho tồn kho và phiếu nhập kho hư cấu (contracts §6, Issue #93).

Allowlist 3 tools:
- Đọc: `get_stock(sku, branch?)`, `list_below_min(branch?)`
- Ghi: `create_stock_request(sku, branch, quantity)` (chỉ `pending_approval`)

Chạy stdio:
    python -m opsagent.mcp.inventory_mcp --data-dir var
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from opsagent.core.schemas import ErrorInfo, Identity, now_vn
from opsagent.core.trace import Tracer
from opsagent.policy import audit

from .client import MCPClient, stdio_params
from .server import build_server

SERVER = "inventory_mcp"
READ_TOOLS = frozenset({"get_stock", "list_below_min"})
WRITE_TOOLS = frozenset({"create_stock_request"})
TOOLS = tuple(sorted(READ_TOOLS | WRITE_TOOLS))


class InventoryFailure(Exception):
    """Lỗi nghiệp vụ hoặc phân quyền chuẩn hoá của `inventory_mcp`."""

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_error_info(self) -> dict[str, Any]:
        return ErrorInfo(code=self.code, message=self.message, retryable=self.retryable).model_dump()


class InventoryTools:
    """Allowlisted Inventory tool handler với kiểm tra `Identity`/branch scope, timeout 10s và audit."""

    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        timeout: float = 10.0,
        max_retries: int = 2,
        audit_path: Path | str | None = None,
        trace: Tracer | None = None,
    ) -> None:
        if timeout <= 0 or not 0 <= max_retries <= 2:
            raise ValueError("Invalid timeout/retry policy")
        self.data_dir = Path(data_dir)
        self.inventory_db = self.data_dir / "inventory.db"
        self.approvals_db = self.data_dir / "approvals.db"
        self.timeout = timeout
        self.max_retries = max_retries
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.trace = trace

    def _connect(self, db_path: Path | None = None) -> sqlite3.Connection:
        target = db_path or self.inventory_db
        if not target.is_file():
            raise InventoryFailure("tool_error", f"Database not found: {target}")
        conn = sqlite3.connect(target, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _verify_identity(identity: dict[str, Any] | Identity | None) -> Identity:
        try:
            ident = identity if isinstance(identity, Identity) else Identity(**(identity or {}))
        except Exception as exc:  # noqa: BLE001
            raise InventoryFailure("policy_denied", f"Invalid caller identity: {exc}") from exc
        if ident.department != "ops" and ident.role not in ("director", "admin"):
            raise InventoryFailure(
                "policy_denied",
                f"Caller {ident.user_id} ({ident.department}/{ident.role}) may not access inventory_mcp",
            )
        return ident

    @staticmethod
    def _resolve_branch_scope(ident: Identity, requested_branch: str | None) -> str | None:
        branch = str(requested_branch or "").strip() or None
        is_central = ident.role in ("director", "admin") or ident.branch in ("hq", "kho_go_vap")
        if is_central:
            return branch
        if branch is not None and branch != ident.branch:
            raise InventoryFailure(
                "policy_denied",
                f"Branch-scoped caller ({ident.branch}) may not access branch '{branch}'",
            )
        return ident.branch

    def _record_audit(
        self, run_id: str, user_id: str | None, tool: str, action: str, decision: str, reason: str
    ) -> None:
        if self.audit_path is None:
            return
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent="ops",
                tool=f"{SERVER}.{tool}",
                resource=f"inventory.{tool}",
                action=action,
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            pass

    def _get_stock(self, ident: Identity, sku: str, branch: str | None = None) -> dict[str, Any]:
        sku_code = str(sku or "").strip()
        if not sku_code:
            raise InventoryFailure("validation_failed", "sku is required")
        scoped_branch = self._resolve_branch_scope(ident, branch)
        with closing(self._connect()) as conn:
            item = conn.execute(
                "SELECT sku, name, unit, min_stock_level, category FROM items WHERE sku = ?", (sku_code,)
            ).fetchone()
            if item is None:
                raise InventoryFailure("not_found", f"Item SKU '{sku_code}' not found")
            if scoped_branch:
                rows = conn.execute(
                    "SELECT branch, quantity, updated_at FROM stocks WHERE sku = ? AND branch = ? ORDER BY branch",
                    (sku_code, scoped_branch),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT branch, quantity, updated_at FROM stocks WHERE sku = ? ORDER BY branch",
                    (sku_code,),
                ).fetchall()
        return {
            **dict(item),
            "stocks": [dict(r) for r in rows],
            "total_quantity": sum(int(r["quantity"]) for r in rows),
        }

    def _list_below_min(self, ident: Identity, branch: str | None = None) -> dict[str, Any]:
        scoped_branch = self._resolve_branch_scope(ident, branch)
        sql = (
            "SELECT s.sku, i.name, i.unit, s.branch, s.quantity, i.min_stock_level, s.updated_at "
            "FROM stocks s JOIN items i ON s.sku = i.sku "
            "WHERE s.quantity <= i.min_stock_level"
        )
        params: list[Any] = []
        if scoped_branch:
            sql += " AND s.branch = ?"
            params.append(scoped_branch)
        sql += " ORDER BY s.branch, s.sku"
        with closing(self._connect()) as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {"items": rows, "count": len(rows), "branch": scoped_branch}

    @staticmethod
    def _parse_positive_int(value: Any, field_name: str) -> int:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise InventoryFailure("validation_failed", f"{field_name} must be a positive integer")
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise InventoryFailure("validation_failed", f"{field_name} must be an integer") from exc
        if parsed <= 0:
            raise InventoryFailure("validation_failed", f"{field_name} must be positive")
        return parsed

    def _resolve_ops_approver(self) -> str:
        hr_db = self.data_dir / "hr.db"
        if hr_db.is_file():
            with closing(self._connect(hr_db)) as hconn:
                if hconn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='employees'").fetchone():
                    row = hconn.execute(
                        "SELECT employee_id FROM employees WHERE department='ops' AND role='manager' "
                        "AND status='active' ORDER BY employee_id LIMIT 1"
                    ).fetchone()
                    if row and row["employee_id"]:
                        return str(row["employee_id"])
        return "emp_009"

    def _create_stock_request(
        self, ident: Identity, run_id: str, sku: str, branch: str, quantity: Any
    ) -> dict[str, Any]:
        sku_code = str(sku or "").strip()
        target_branch = self._resolve_branch_scope(ident, branch)
        if not sku_code or not target_branch:
            raise InventoryFailure("validation_failed", "sku and branch are required")
        qty = self._parse_positive_int(quantity, "quantity")
        if not self.approvals_db.is_file():
            raise InventoryFailure("tool_error", f"approvals.db not found at {self.approvals_db}")

        request_id = f"stk_{uuid.uuid4().hex[:12]}"
        apr_id = f"apr_{uuid.uuid4().hex[:12]}"
        created_at = now_vn().isoformat(timespec="seconds")
        approver_user_id = self._resolve_ops_approver()

        with closing(self._connect()) as conn:
            item = conn.execute("SELECT name, unit FROM items WHERE sku = ?", (sku_code,)).fetchone()
            if item is None:
                raise InventoryFailure("not_found", f"Item SKU '{sku_code}' not found")
            if conn.execute("SELECT 1 FROM branches WHERE branch_id = ?", (target_branch,)).fetchone() is None:
                raise InventoryFailure("not_found", f"Branch '{target_branch}' not found")
            existing = conn.execute(
                "SELECT request_id, approval_id, status, created_by, created_at FROM stock_requests "
                "WHERE sku = ? AND branch = ? AND quantity = ? AND status = 'pending_approval' LIMIT 1",
                (sku_code, target_branch, qty),
            ).fetchone()
            if existing is not None:
                return {
                    "request_id": existing["request_id"],
                    "approval_id": existing["approval_id"],
                    "sku": sku_code,
                    "branch": target_branch,
                    "quantity": qty,
                    "status": existing["status"],
                    "created_by": existing["created_by"],
                    "created_at": existing["created_at"],
                    "idempotent": True,
                }

            item_name, unit = item["name"], item["unit"]
            payload = json.dumps(
                {"request_id": request_id, "sku": sku_code, "branch": target_branch, "quantity": qty},
                ensure_ascii=False,
            )
            conn.execute("ATTACH DATABASE ? AS apr_db", (str(self.approvals_db),))
            try:
                has_apr = conn.execute(
                    "SELECT name FROM apr_db.sqlite_master WHERE type='table' AND name='approvals'"
                ).fetchone()
                if not has_apr:
                    raise InventoryFailure("tool_error", "approvals table missing in approvals.db")
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO stock_requests "
                    "(request_id, sku, branch, quantity, status, approval_id, created_by, created_at) "
                    "VALUES (?, ?, ?, ?, 'pending_approval', ?, ?, ?)",
                    (request_id, sku_code, target_branch, qty, apr_id, ident.user_id, created_at),
                )
                conn.execute(
                    "INSERT INTO apr_db.approvals "
                    "(approval_id, run_id, kind, title, payload_json, requested_by, approver_user_id, "
                    "status, created_at, decided_at, decision_note) "
                    "VALUES (?, ?, 'stock_request', ?, ?, ?, ?, 'pending_approval', ?, NULL, NULL)",
                    (
                        apr_id,
                        run_id,
                        f"Đề xuất nhập kho {item_name} ({qty} {unit})",
                        payload,
                        ident.user_id,
                        approver_user_id,
                        created_at,
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute("DETACH DATABASE apr_db")

        return {
            "request_id": request_id,
            "approval_id": apr_id,
            "sku": sku_code,
            "branch": target_branch,
            "quantity": qty,
            "status": "pending_approval",
            "approver_user_id": approver_user_id,
            "created_by": ident.user_id,
            "created_at": created_at,
        }

    def _dispatch(self, name: str, ident: Identity, run_id: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        if name == "get_stock":
            return self._get_stock(ident, kwargs.get("sku", ""), kwargs.get("branch"))
        if name == "list_below_min":
            return self._list_below_min(ident, kwargs.get("branch"))
        if name == "create_stock_request":
            return self._create_stock_request(
                ident, run_id, kwargs.get("sku", ""), kwargs.get("branch", ""), kwargs.get("quantity")
            )
        raise InventoryFailure("policy_denied", f"Tool '{name}' is outside the inventory_mcp allowlist")

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Identity | None,
        run_id: str = "run_inventory",
        **kwargs: Any,
    ) -> dict[str, Any]:
        tool_name = name.removeprefix(f"{SERVER}.")
        action = "write" if tool_name in WRITE_TOOLS else "read"
        uid = identity.user_id if isinstance(identity, Identity) else (identity or {}).get("user_id")
        try:
            verified = self._verify_identity(identity)
            if tool_name not in READ_TOOLS and tool_name not in WRITE_TOOLS:
                raise InventoryFailure("policy_denied", f"Tool '{tool_name}' is outside the inventory_mcp allowlist")
            retries = self.max_retries if tool_name in READ_TOOLS else 0
            last_failure: InventoryFailure | None = None
            for _attempt in range(retries + 1):
                try:
                    pool = ThreadPoolExecutor(max_workers=1)
                    future = pool.submit(self._dispatch, tool_name, verified, run_id, kwargs)
                    try:
                        result = future.result(timeout=self.timeout)
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
                    self._record_audit(run_id, verified.user_id, tool_name, action, "allow", "ok")
                    return result
                except TimeoutError:
                    last_failure = InventoryFailure(
                        "tool_timeout", "Inventory tool timed out", retryable=(tool_name in READ_TOOLS)
                    )
                except InventoryFailure as exc:
                    last_failure = exc
                    if not exc.retryable:
                        break
                except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
                    last_failure = InventoryFailure("validation_failed", str(exc))
                    break
                except sqlite3.OperationalError:
                    last_failure = InventoryFailure(
                        "tool_error", "Inventory database temporarily unavailable", retryable=(tool_name in READ_TOOLS)
                    )
            assert last_failure is not None
            raise last_failure
        except InventoryFailure as exc:
            self._record_audit(run_id, uid, tool_name, action, "deny", exc.code)
            return {"error": exc.to_error_info()}


def build_inventory_server(tools: InventoryTools) -> MCPServer:
    """Bọc `InventoryTools` thành MCP server; `identity` và `run_id` do harness gắn."""

    def get_stock(identity: dict, run_id: str, sku: str, branch: str | None = None) -> dict[str, Any]:
        """Read current stock quantity of an item SKU at a specific branch or across allowed branches."""
        return tools.call("get_stock", identity, run_id=run_id, sku=sku, branch=branch)

    def list_below_min(identity: dict, run_id: str, branch: str | None = None) -> dict[str, Any]:
        """List items whose stock quantity is at or below min_stock_level."""
        return tools.call("list_below_min", identity, run_id=run_id, branch=branch)

    def create_stock_request(identity: dict, run_id: str, sku: str, branch: str, quantity: int) -> dict[str, Any]:
        """Create a stock replenishment request in pending_approval status."""
        return tools.call("create_stock_request", identity, run_id=run_id, sku=sku, branch=branch, quantity=quantity)

    return build_server(
        SERVER,
        [get_stock, list_below_min, create_stock_request],
        instructions="Fictional inventory system of Go Moc Coffee. Every tool checks caller identity and branch scope.",
    )


class InventoryMCPClient:
    """Adapter phía harness cho `inventory_mcp` (hỗ trợ `inproc` và `stdio`)."""

    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        trace: Tracer | None = None,
        transport: str = "inproc",
        server_tools: InventoryTools | None = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.trace = trace
        self.transport = transport
        if transport == "inproc":
            self.server_tools = server_tools or InventoryTools(data_dir, audit_path=audit_path, trace=trace)
            target = build_inventory_server(self.server_tools)
        elif transport == "stdio":
            self.server_tools = None
            target = stdio_params(
                "opsagent.mcp.inventory_mcp",
                "--data-dir",
                str(Path(data_dir).resolve()),
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            )
        else:
            raise ValueError(f"Unknown MCP transport: {transport}")

        self.client = MCPClient(SERVER, target, timeout=15.0, no_retry=WRITE_TOOLS, on_call=self._record)

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Identity,
        run_id: str = "run_inventory",
        **kwargs: Any,
    ) -> dict[str, Any]:
        ident_dict = identity.model_dump() if isinstance(identity, Identity) else dict(identity)
        args = {"identity": ident_dict, "run_id": run_id, **{k: v for k, v in kwargs.items() if v is not None}}
        return self.client.call(name.removeprefix(f"{SERVER}."), args, context={"run_id": run_id})

    def _record(self, record: dict[str, Any]) -> None:
        if self.trace is None:
            return
        ident = record["arguments"].get("identity") or {}
        arguments = {k: v for k, v in record["arguments"].items() if k not in {"identity", "run_id"}}
        self.trace.span(
            run_id=record["run_id"],
            kind="mcp",
            name=f"{record['server']}.{record['tool']}",
            user_id=ident.get("user_id"),
            role=ident.get("role"),
            department=ident.get("department"),
            input=arguments,
            output=record["result"],
            duration_ms=record["duration_ms"],
            attempt=record["attempt"],
            transport=self.transport,
        )

    def close(self) -> None:
        self.client.close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="inventory_mcp stdio server (fictional data)")
    parser.add_argument("--data-dir", default="var")
    args = parser.parse_args(argv)
    build_inventory_server(InventoryTools(args.data_dir)).run("stdio")


if __name__ == "__main__":
    main()
