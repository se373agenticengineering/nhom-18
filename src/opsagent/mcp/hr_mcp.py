"""hr_mcp: MCP server cho dữ liệu HR hư cấu (UC-03), dựng trên khung `opsagent.mcp.server`.

Policy tầng 2 nằm trong server: mỗi tool đi qua `HRTools.call`, nơi repository kiểm
`identity` và phạm vi nhân viên/chi nhánh trước khi đọc hay ghi. Server ghi 1 dòng
trace `tool` và 1 dòng audit cho mỗi lần chạy; client ghi thêm 1 dòng trace `mcp`.

Chạy stdio:
    python -m opsagent.mcp.hr_mcp --data-dir var/uc03 --fixture-dir data/hr
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from opsagent.hr.repository import HRRepository
from opsagent.hr.tools import HRTools
from opsagent.hr.trace import Trace

from .client import MCPClient, stdio_params
from .server import build_server

SERVER = "hr_mcp"
TOOLS = (
    "get_employee",
    "get_leave_balance",
    "get_shift_schedule",
    "get_attendance",
    "update_leave",
    "list_employees",
    "create_employee",
)
WRITE_TOOLS = frozenset({"update_leave", "create_employee"})


def build_hr_server(tools: HRTools) -> MCPServer:
    """Bọc `HRTools` thành MCP server; `identity` và `run_id` do harness gắn."""

    def get_employee(identity: dict, run_id: str, employee_id: str) -> dict:
        """Read one employee profile (no salary). Caller must be the employee or their branch manager/HR."""
        return tools.call("get_employee", identity, run_id=run_id, employee_id=employee_id)

    def get_leave_balance(identity: dict, run_id: str, employee_id: str, year: int) -> dict:
        """Read an employee's leave balance for a year."""
        return tools.call("get_leave_balance", identity, run_id=run_id, employee_id=employee_id, year=year)

    def get_shift_schedule(
        identity: dict, run_id: str, branch: str, date_from: str, date_to: str, employee_id: str | None = None
    ) -> dict:
        """Read shifts of a branch between two ISO dates; staff only see their own shifts."""
        return tools.call(
            "get_shift_schedule",
            identity,
            run_id=run_id,
            branch=branch,
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
        )

    def get_attendance(
        identity: dict, run_id: str, branch: str, date_from: str, date_to: str, employee_id: str | None = None
    ) -> dict:
        """Read attendance records of a branch between two ISO dates; staff only see their own records."""
        return tools.call(
            "get_attendance",
            identity,
            run_id=run_id,
            branch=branch,
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
        )

    def update_leave(identity: dict, run_id: str, approval_id: str) -> dict:
        """Apply an approved leave request. Only works when the approval status is `approved`."""
        return tools.call("update_leave", identity, run_id=run_id, approval_id=approval_id)

    def list_employees(identity: dict, run_id: str, branch: str | None = None) -> dict:
        """List employee profiles the caller may see (HR managers/directors: all; managers: own branch)."""
        return tools.call("list_employees", identity, run_id=run_id, branch=branch)

    def create_employee(
        identity: dict,
        run_id: str,
        full_name: str,
        department: str,
        role: str,
        branch: str,
        joined_date: str | None = None,
        manager_id: str | None = None,
    ) -> dict:
        """Create a new fictional employee record. Only HR managers or directors may call it."""
        return tools.call(
            "create_employee",
            identity,
            run_id=run_id,
            full_name=full_name,
            department=department,
            role=role,
            branch=branch,
            joined_date=joined_date,
            manager_id=manager_id,
        )

    return build_server(
        SERVER,
        [
            get_employee,
            get_leave_balance,
            get_shift_schedule,
            get_attendance,
            update_leave,
            list_employees,
            create_employee,
        ],
        instructions="Fictional HR system of Go Moc Coffee. Every tool checks the caller identity server-side.",
    )


class HRMCPClient:
    """Adapter phía harness: cùng giao diện `call(name, identity, run_id, **kwargs)` như `HRTools`.

    `transport="inproc"` nối thẳng MCPServer trong process (vẫn qua giao thức MCP),
    để test có thể thay handler của `HRTools` phía server. `transport="stdio"` chạy
    server thành process con.
    """

    def __init__(
        self,
        data_dir,
        fixture_dir,
        trace: Trace | None,
        *,
        transport: str | None = None,
        server_tools: HRTools | None = None,
        repository: HRRepository | None = None,
    ):
        self.trace = trace
        # Repository cục bộ chỉ để agent đọc cấu hình policy/context, không đọc dữ liệu nhân viên.
        self.repository = repository
        self.transport = transport or os.environ.get("OPSAGENT_MCP_TRANSPORT", "inproc")
        if self.transport == "inproc":
            self.server_tools = server_tools
            target = build_hr_server(server_tools)
        elif self.transport == "stdio":
            self.server_tools = None
            company_args = []
            if repository is not None and repository.company_db is not None:
                company_args = ["--company-db", str(repository.company_db.resolve())]
            target = stdio_params(
                "opsagent.mcp.hr_mcp",
                "--data-dir",
                str(Path(data_dir).resolve()),
                "--fixture-dir",
                str(Path(fixture_dir).resolve()),
                *company_args,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
            )
        else:
            raise ValueError(f"Unknown MCP transport: {self.transport}")
        # Server đã tự retry lỗi retryable theo HRTools, client không retry lần nữa.
        self.client = MCPClient(
            SERVER, target, timeout=self._server_budget(), no_retry=WRITE_TOOLS, on_call=self._record
        )

    def _server_budget(self) -> float:
        timeout = self.server_tools.timeout if self.server_tools else 10.0
        retries = self.server_tools.max_retries if self.server_tools else 2
        return timeout * (retries + 1) + 5

    # Thuộc tính của HRTools phía server, giữ tương thích cho harness và test inproc.
    @property
    def handlers(self):
        return self._require_inproc().handlers

    @property
    def timeout(self):
        return self.server_tools.timeout if self.server_tools else 10.0

    @timeout.setter
    def timeout(self, value):
        self._require_inproc().timeout = value

    @property
    def max_retries(self):
        return self.server_tools.max_retries if self.server_tools else 2

    @max_retries.setter
    def max_retries(self, value):
        self._require_inproc().max_retries = value

    def _require_inproc(self) -> HRTools:
        if self.server_tools is None:
            raise AttributeError("Server-side HR tools are only reachable with the inproc transport")
        return self.server_tools

    def call(self, name, identity, run_id="run_tool", **kwargs):
        name = name.removeprefix(SERVER + ".")
        who = identity.model_dump() if hasattr(identity, "model_dump") else identity
        arguments = {"identity": who, "run_id": run_id, **{k: v for k, v in kwargs.items() if v is not None}}
        self.client.timeout = self._server_budget()
        return self.client.call(name, arguments, context={"run_id": run_id})

    def _record(self, record):
        if self.trace is None:
            return
        arguments = {k: v for k, v in record["arguments"].items() if k not in {"identity", "run_id"}}
        self.trace.event(
            record["run_id"],
            "mcp",
            f"{record['server']}.{record['tool']}",
            record["arguments"].get("identity"),
            input=arguments,
            output=record["result"],
            duration_ms=record["duration_ms"],
            attempt=record["attempt"],
            transport=self.transport,
        )

    def close(self):
        self.client.close()


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="hr_mcp stdio server (fictional data)")
    parser.add_argument("--data-dir", default="var/uc03")
    parser.add_argument("--fixture-dir", default="data/hr")
    parser.add_argument("--company-db", type=Path)
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    repository = HRRepository(data_dir / "hr.db", args.fixture_dir, company_db=args.company_db)
    repository.seed()
    build_hr_server(HRTools(repository, Trace(data_dir / "traces"))).run("stdio")


if __name__ == "__main__":
    main()
