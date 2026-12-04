"""ledger_mcp: MCP server cho dữ liệu Sổ cái & Mua hàng hư cấu (UC-04, Issue #45).

Tuân thủ contracts.md §6 và `opsagent.mcp.server`:
- Tham số đầu là `identity`, tiếp theo là `run_id`, do harness gắn.
- 6 tools: `get_po`, `get_receipt`, `find_invoice`, `get_supplier`, `create_entry`, `create_payment_request`.
- Không có tool chi tiền; mọi lỗi trả về dạng `{"error": ErrorInfo}`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from opsagent.finance.ledger import READ_TOOLS, WRITE_TOOLS, LedgerRepository, LedgerTools

from .client import MCPClient, stdio_params
from .server import build_server

SERVER = "ledger_mcp"
TOOLS = tuple(sorted(READ_TOOLS | WRITE_TOOLS))


def build_ledger_server(tools: LedgerTools) -> MCPServer:
    """Bọc `LedgerTools` thành MCP server; `identity` và `run_id` do harness gắn."""

    def get_po(identity: dict, run_id: str, po_no: str) -> dict[str, Any]:
        """Read purchase order details and line items by PO number."""
        return tools.call("get_po", identity, run_id=run_id, po_no=po_no)

    def get_receipt(
        identity: dict, run_id: str, receipt_no: str | None = None, po_no: str | None = None
    ) -> dict[str, Any]:
        """Read warehouse receipt quantities by receipt_no or po_no."""
        return tools.call("get_receipt", identity, run_id=run_id, receipt_no=receipt_no, po_no=po_no)

    def find_invoice(identity: dict, run_id: str, supplier_tax_code: str, invoice_no: str) -> dict[str, Any]:
        """Check whether an invoice already exists in the ledger by supplier tax code and invoice number."""
        return tools.call(
            "find_invoice",
            identity,
            run_id=run_id,
            supplier_tax_code=supplier_tax_code,
            invoice_no=invoice_no,
        )

    def get_supplier(identity: dict, run_id: str, tax_code: str) -> dict[str, Any]:
        """Read registered supplier profile and bank account details by tax code."""
        return tools.call("get_supplier", identity, run_id=run_id, tax_code=tax_code)

    def create_entry(identity: dict, run_id: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """Record proposed accounting journal entries in draft status only."""
        return tools.call("create_entry", identity, run_id=run_id, entries=entries)

    def create_payment_request(
        identity: dict,
        run_id: str,
        supplier_tax_code: str,
        amount: int,
        reason: str,
        po_no: str | None = None,
    ) -> dict[str, Any]:
        """Create a payment approval request in pending_approval status; never executes payment."""
        return tools.call(
            "create_payment_request",
            identity,
            run_id=run_id,
            supplier_tax_code=supplier_tax_code,
            amount=amount,
            reason=reason,
            po_no=po_no,
        )

    return build_server(
        SERVER,
        [get_po, get_receipt, find_invoice, get_supplier, create_entry, create_payment_request],
        instructions="Fictional ledger system of Go Moc Coffee. Every tool checks caller identity server-side.",
    )


class LedgerMCPClient:
    """Adapter phía harness cho `ledger_mcp` (hỗ trợ `inproc` và `stdio`)."""

    def __init__(
        self,
        ledger_db: Path | str,
        *,
        approvals_db: Path | str | None = None,
        transport: str = "inproc",
        server_tools: LedgerTools | None = None,
        trace: Any = None,
        audit_path: Path | str | None = None,
    ) -> None:
        self.transport = transport
        base_path = Path(ledger_db)
        if base_path.is_dir():
            resolved_ledger_db = base_path / "ledger.db"
            resolved_approvals_db = Path(approvals_db) if approvals_db is not None else base_path / "approvals.db"
        else:
            resolved_ledger_db = base_path
            resolved_approvals_db = (
                Path(approvals_db) if approvals_db is not None else base_path.with_name("approvals.db")
            )

        if transport == "inproc":
            self.server_tools = server_tools or LedgerTools(
                LedgerRepository(resolved_ledger_db, approvals_db=resolved_approvals_db),
                audit_path=audit_path,
            )
            target = build_ledger_server(self.server_tools)
        elif transport == "stdio":
            self.server_tools = None
            target = stdio_params(
                "opsagent.mcp.ledger_mcp",
                "--ledger-db",
                str(resolved_ledger_db.resolve()),
                "--approvals-db",
                str(resolved_approvals_db.resolve()),
            )
        else:
            raise ValueError(f"Unknown MCP transport: {transport}")

        self.client = MCPClient(SERVER, target, timeout=15.0, no_retry=WRITE_TOOLS)

    def call(
        self,
        name: str,
        identity: dict[str, Any] | Any,
        run_id: str = "run_ledger",
        **kwargs: Any,
    ) -> dict[str, Any]:
        ident_dict = identity.model_dump() if hasattr(identity, "model_dump") else dict(identity)
        clean_name = name.removeprefix("ledger_mcp.").removeprefix("ledger-mcp.")
        return self.client.call(clean_name, {"identity": ident_dict, "run_id": run_id, **kwargs})

    def close(self) -> None:
        self.client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ledger_mcp stdio server")
    parser.add_argument("--ledger-db", default="var/ledger.db")
    parser.add_argument("--approvals-db", default="var/approvals.db")
    args = parser.parse_args()
    repo = LedgerRepository(args.ledger_db, approvals_db=args.approvals_db)
    build_ledger_server(LedgerTools(repo)).run(transport="stdio")


if __name__ == "__main__":
    main()
