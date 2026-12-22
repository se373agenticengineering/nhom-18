"""crm_mcp: MCP server cho khách hàng và doanh thu bán hàng hư cấu (contracts §6, Issue #93).

Allowlist CRM:
- `search_customer(query)`
- `get_sales_summary(date_from, date_to, branch?)`
- `get_customer`, `create_customer`, `update_deal`

Chạy stdio:
    python -m opsagent.mcp.crm_mcp --data-dir var
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from opsagent.core.schemas import ErrorInfo, Identity
from opsagent.core.trace import Tracer
from opsagent.policy import audit, hooks
from opsagent.policy.engine import resolve_branch_scope
from opsagent.sales.crm import CustomerForm, SalesError, create_customer, customer, phone_key, update_deal
from opsagent.sales.resolve import rank_customers

from .client import MCPClient, stdio_params
from .server import build_server

SERVER = "crm_mcp"
SALES_REPORT_ROLES = frozenset({"staff", "manager", "director"})  # khớp `sales-report-read` trong policy.yaml
READ_TOOLS = frozenset({"search_customer", "get_sales_summary", "get_customer"})
WRITE_TOOLS = frozenset({"create_customer", "update_deal"})
TOOLS = tuple(sorted(READ_TOOLS | WRITE_TOOLS))


class CrmFailure(Exception):
    """Lỗi nghiệp vụ hoặc phân quyền chuẩn hoá của `crm_mcp`."""

    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def to_error_info(self) -> dict[str, Any]:
        return ErrorInfo(code=self.code, message=self.message, retryable=self.retryable).model_dump()


class CrmTools:
    """Allowlisted CRM tool handler với kiểm tra `Identity`/RBAC, timeout 10s và audit log."""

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
        self.crm_db = self.data_dir / "crm.db"
        self.timeout = timeout
        self.max_retries = max_retries
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.trace = trace

    def _connect(self) -> sqlite3.Connection:
        if not self.crm_db.is_file():
            raise CrmFailure("tool_error", f"Database not found: {self.crm_db}")
        conn = sqlite3.connect(self.crm_db, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _verify_identity(identity: dict[str, Any] | Identity | None) -> Identity:
        try:
            ident = identity if isinstance(identity, Identity) else Identity(**(identity or {}))
        except Exception as exc:  # noqa: BLE001
            raise CrmFailure("policy_denied", f"Invalid caller identity: {exc}") from exc
        if ident.department not in ("sales", "marketing", "cs") and ident.role not in ("director", "admin"):
            raise CrmFailure(
                "policy_denied",
                f"Caller {ident.user_id} ({ident.department}/{ident.role}) may not access crm_mcp",
            )
        return ident

    @staticmethod
    def _resolve_branch_scope(ident: Identity, requested_branch: str | None) -> str | None:
        allowed, scoped, _reason = resolve_branch_scope(ident, requested_branch)
        if not allowed:
            branch = str(requested_branch or "").strip()
            raise CrmFailure(
                "policy_denied",
                f"Branch-scoped caller ({ident.branch}) may not access sales of branch '{branch}'",
            )
        return scoped

    def _record_audit(self, run_id: str, user_id: str | None, tool: str, decision: str, reason: str) -> None:
        if self.audit_path is None and tool not in WRITE_TOOLS:
            return
        try:
            audit.append(
                run_id=run_id,
                user_id=user_id,
                agent="sales",
                tool=f"{SERVER}.{tool}",
                resource=f"crm.{tool}",
                action="write" if tool in WRITE_TOOLS else "read",
                decision=decision,
                reason=reason,
                path=self.audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            pass

    def _search_customer(self, query: str, fuzzy: bool = False) -> dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            raise CrmFailure("validation_failed", "query is required")
        like = f"%{q}%"
        with closing(self._connect()) as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT customer_id, name, phone, email, tier, points, created_at "
                    "FROM customers WHERE customer_id LIKE ? OR name LIKE ? OR phone LIKE ? OR email LIKE ? "
                    "ORDER BY customer_id",
                    (like, like, like, like),
                ).fetchall()
            ]
            number = phone_key(q)
            if len(number) >= 9:
                seen = {item["customer_id"] for item in rows}
                for row in conn.execute(
                    "SELECT customer_id, name, phone, email, tier, points, created_at FROM customers"
                ):
                    if row["customer_id"] not in seen and phone_key(row["phone"]) == number:
                        rows.append(dict(row))
            if fuzzy and not rows:
                everyone = conn.execute(
                    "SELECT customer_id, name, phone, email, tier, points, created_at FROM customers"
                )
                rows = rank_customers([dict(r) for r in everyone], q)
            elif fuzzy:
                rows = [r | {"match": 1.0} for r in rows]
        return {"customers": rows, "count": len(rows)}

    def _get_sales_summary(
        self, ident: Identity, date_from: str, date_to: str, branch: str | None = None
    ) -> dict[str, Any]:
        from datetime import date, timedelta

        d_from = str(date_from or "").strip()
        d_to = str(date_to or "").strip()
        try:
            dt_from = date.fromisoformat(d_from)
            dt_to = date.fromisoformat(d_to)
        except ValueError as exc:
            raise CrmFailure("validation_failed", "date_from and date_to must be valid ISO dates (YYYY-MM-DD)") from exc
        if dt_from > dt_to:
            raise CrmFailure(
                "validation_failed", "date_from and date_to must be valid ISO dates (date_from <= date_to)"
            )
        next_day = (dt_to + timedelta(days=1)).isoformat()
        scoped_branch = self._resolve_branch_scope(ident, branch)
        sql = (
            "SELECT branch, COUNT(*) AS order_count, COALESCE(SUM(total_amount), 0) AS revenue "
            "FROM orders WHERE order_date >= ? AND order_date < ?"
        )
        params: list[Any] = [dt_from.isoformat(), next_day]
        if scoped_branch:
            sql += " AND branch = ?"
            params.append(scoped_branch)
        sql += " GROUP BY branch ORDER BY branch"
        with closing(self._connect()) as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        return {
            "date_from": d_from,
            "date_to": d_to,
            "branch": scoped_branch,
            "order_count": sum(int(r["order_count"]) for r in rows),
            "total_revenue": sum(int(r["revenue"]) for r in rows),
            "by_branch": rows,
        }

    def _dispatch(self, name: str, ident: Identity, kwargs: dict[str, Any]) -> dict[str, Any]:
        if name == "search_customer":
            return self._search_customer(kwargs.get("query", ""), bool(kwargs.get("fuzzy", False)))
        if name == "get_customer":
            return customer(self._connect, kwargs["customer_id"])
        if name == "create_customer":
            return create_customer(self._connect, CustomerForm.model_validate(kwargs["form"]))
        if name == "update_deal":
            value = kwargs.get("value")
            return update_deal(
                self._connect, kwargs["customer_id"], kwargs["stage"], kwargs["note"], value=value, owner=ident.user_id
            )
        if name == "get_sales_summary":
            return self._get_sales_summary(
                ident, kwargs.get("date_from", ""), kwargs.get("date_to", ""), kwargs.get("branch")
            )
        raise CrmFailure("policy_denied", f"Tool '{name}' is outside the crm_mcp allowlist")

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Identity | None,
        run_id: str = "run_crm",
        **kwargs: Any,
    ) -> dict[str, Any]:
        tool_name = name.removeprefix(f"{SERVER}.")
        uid = identity.user_id if isinstance(identity, Identity) else (identity or {}).get("user_id")
        try:
            verified = self._verify_identity(identity)
            if tool_name not in TOOLS:
                raise CrmFailure("policy_denied", f"Tool '{tool_name}' is outside the crm_mcp allowlist")
            if tool_name in WRITE_TOOLS or tool_name == "get_customer":
                decision = hooks.check_tool(
                    verified, "sales", f"{SERVER}.{tool_name}", run_id=run_id, write_audit=False
                )
                if not decision.allowed:
                    raise CrmFailure("policy_denied", "CRM tool requires authorized Sales staff or director")
            if tool_name == "get_sales_summary" and not (
                verified.role == "director" or (verified.department == "sales" and verified.role in SALES_REPORT_ROLES)
            ):
                # Cùng điều kiện với luật `sales-report-read` (tầng 1): phòng Sales (staff, manager, director) và
                # director; admin không đọc doanh thu, kể cả admin thuộc phòng Sales.
                raise CrmFailure(
                    "policy_denied",
                    f"Caller {verified.user_id} ({verified.department}/{verified.role}) may not read sales reports",
                )
            last_failure: CrmFailure | None = None
            for _attempt in range(1 if tool_name in WRITE_TOOLS else self.max_retries + 1):
                try:
                    pool = ThreadPoolExecutor(max_workers=1)
                    future = pool.submit(self._dispatch, tool_name, verified, kwargs)
                    try:
                        result = future.result(timeout=self.timeout)
                    finally:
                        pool.shutdown(wait=False, cancel_futures=True)
                    self._record_audit(run_id, verified.user_id, tool_name, "allow", "ok")
                    return result
                except TimeoutError:
                    last_failure = CrmFailure(
                        "tool_timeout", "CRM tool timed out", retryable=tool_name not in WRITE_TOOLS
                    )
                except ValidationError:
                    # Không dùng str(exc): chuỗi đó chứa giá trị người dùng nhập và sẽ lọt vào trace.
                    last_failure = CrmFailure("validation_failed", "Dữ liệu khách hàng không hợp lệ.")
                    break
                except SalesError as exc:
                    last_failure = CrmFailure(exc.code, str(exc))
                    break
                except CrmFailure as exc:
                    last_failure = exc
                    if not exc.retryable:
                        break
                except sqlite3.Error:
                    last_failure = CrmFailure(
                        "tool_error", "CRM database temporarily unavailable", retryable=tool_name not in WRITE_TOOLS
                    )
            assert last_failure is not None
            raise last_failure
        except CrmFailure as exc:
            self._record_audit(run_id, uid, tool_name, "deny", exc.code)
            return {"error": exc.to_error_info()}


def build_crm_server(tools: CrmTools) -> MCPServer:
    """Bọc `CrmTools` thành MCP server; `identity` và `run_id` do harness gắn."""

    def search_customer(identity: dict, run_id: str, query: str, fuzzy: bool = False) -> dict[str, Any]:
        """Search fictional customers by ID, name, phone, or email. fuzzy ranks near names when nothing matches."""
        return tools.call("search_customer", identity, run_id=run_id, query=query, fuzzy=fuzzy)

    def get_sales_summary(
        identity: dict, run_id: str, date_from: str, date_to: str, branch: str | None = None
    ) -> dict[str, Any]:
        """Aggregate order count and revenue between two ISO dates, optionally filtered by branch."""
        return tools.call(
            "get_sales_summary", identity, run_id=run_id, date_from=date_from, date_to=date_to, branch=branch
        )

    def get_customer(identity: dict, run_id: str, customer_id: str) -> dict:
        """Return one confirmed CRM record for the quote workflow."""
        return tools.call("get_customer", identity, run_id=run_id, customer_id=customer_id)

    def create_customer(identity: dict, run_id: str, form: dict) -> dict:
        """Propose or create a fictional customer after duplicate checks."""
        return tools.call("create_customer", identity, run_id=run_id, form=form)

    def update_deal(
        identity: dict, run_id: str, customer_id: str, stage: str, note: str, value: int | None = None
    ) -> dict:
        """Update the stage, note and expected monthly value (VND) for the selected customer."""
        return tools.call(
            "update_deal", identity, run_id=run_id, customer_id=customer_id, stage=stage, note=note, value=value
        )

    return build_server(
        SERVER,
        [search_customer, get_sales_summary, get_customer, create_customer, update_deal],
        instructions="Fictional CRM system of Go Moc Coffee. Every tool checks caller identity server-side.",
    )


class CrmMCPClient:
    """Adapter phía harness cho `crm_mcp` (hỗ trợ `inproc` và `stdio`)."""

    def __init__(
        self,
        data_dir: Path | str = "var",
        *,
        trace: Tracer | None = None,
        transport: str = "inproc",
        server_tools: CrmTools | None = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.trace = trace
        self.transport = transport
        if transport == "inproc":
            self.server_tools = server_tools or CrmTools(data_dir, audit_path=audit_path, trace=trace)
            target = build_crm_server(self.server_tools)
        elif transport == "stdio":
            self.server_tools = None
            target = stdio_params(
                "opsagent.mcp.crm_mcp",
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
        run_id: str = "run_crm",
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
    parser = argparse.ArgumentParser(description="crm_mcp stdio server (fictional data)")
    parser.add_argument("--data-dir", default="var")
    args = parser.parse_args(argv)
    build_crm_server(CrmTools(args.data_dir)).run("stdio")


if __name__ == "__main__":
    main()
