"""Hai MCP server UC-05. Mail chỉ tạo nháp cục bộ."""

import argparse
import logging
import sqlite3
from email.message import EmailMessage
from pathlib import Path

from pydantic import ValidationError

from opsagent.core.schemas import ErrorInfo, Identity
from opsagent.mcp.crm_mcp import CrmTools
from opsagent.mcp.server import build_server
from opsagent.policy import audit, hooks
from opsagent.sales.board import record_quote
from opsagent.sales.crm import SalesError, customer
from opsagent.sales.quote import QuoteForm, catalog, docx, prepare, save_file


def verify_sales(raw):
    try:
        identity = Identity.model_validate(raw)
    except ValidationError as exc:
        raise SalesError("policy_denied", "Danh tính không hợp lệ.") from exc
    if not (identity.role == "director" or (identity.department == "sales" and identity.role in {"staff", "manager"})):
        raise SalesError("policy_denied", "Chỉ Sales hoặc giám đốc được dùng công cụ báo giá.")
    return identity


def sales_call(operation, identity, tool, run_id, *args, audit_path=None):
    write = tool != "sheets_mcp.get_price"
    resource = "sales.quote" if write else "sales.catalog"
    try:
        ident = verify_sales(identity)
        verdict = hooks.check_tool(ident, "sales", tool, run_id=run_id, write_audit=False)
        if not verdict.allowed:
            raise SalesError("policy_denied", "Không có quyền dùng công cụ Sales.")
        result = operation(ident, *args)
    except SalesError as exc:
        result = {"error": ErrorInfo(code=exc.code, message=str(exc)).model_dump()}
    except ValidationError:
        result = {"error": ErrorInfo(code="validation_failed", message="Dữ liệu báo giá không hợp lệ.").model_dump()}
    except (sqlite3.Error, OSError):
        result = {
            "error": ErrorInfo(
                code="tool_error", message="Dữ liệu Sales tạm thời không truy cập được.", retryable=not write
            ).model_dump()
        }
    if write:
        reason = result.get("error", {}).get("code") or " ".join(
            str(result[k]) for k in ("status", "quote_id", "approval_id") if result.get(k)
        )
        try:
            audit.append(
                run_id=run_id,
                user_id=identity.get("user_id"),
                agent="sales",
                tool=tool,
                resource=resource,
                action="write",
                decision="deny" if "error" in result else "allow",
                reason=reason,
                path=audit_path,
            )
        except (audit.AuditCorrupt, OSError):
            logging.getLogger(__name__).warning("Không ghi được audit cho %s (run_id=%s)", tool, run_id)
    return result


def build_sheets_server(db_dir, *, audit_path=None):
    tools = CrmTools(db_dir)

    def get_price(identity: dict, run_id: str, sku: str) -> dict:
        """Return one SKU from the fictional price sheet."""

        def read(_identity):
            policy = catalog()
            item = policy["prices"].get(sku.strip().upper())
            if item is None:
                raise SalesError("not_found", "SKU không có trong bảng giá.")
            return item | {"sku": sku.strip().upper(), "discounts": policy["discounts"]}

        return sales_call(read, identity, "sheets_mcp.get_price", run_id)

    def quote_operation(ident, run_id, raw, should_save):
        form = QuoteForm.model_validate(raw)
        quote = prepare(db_dir, ident, run_id, form, customer(tools._connect, form.customer_id), audit_path=audit_path)
        if should_save and quote["status"] == "ready":
            save_file(db_dir, quote["quote_id"] + ".owner", ident.user_id.encode())
            quote["filename"] = save_file(db_dir, quote["quote_id"] + ".docx", docx(quote))
            record_quote(db_dir, quote, ident, save_file)
            quote["status"] = "saved"
        return quote

    def prepare_quote(identity: dict, run_id: str, quote: dict) -> dict:
        """Recompute prices and request discount approval if needed."""
        return sales_call(
            quote_operation, identity, "sheets_mcp.prepare_quote", run_id, run_id, quote, False, audit_path=audit_path
        )

    def save_quote(identity: dict, run_id: str, quote: dict) -> dict:
        """Save a company DOCX quote after server-side validation."""
        return sales_call(
            quote_operation, identity, "sheets_mcp.save_quote", run_id, run_id, quote, True, audit_path=audit_path
        )

    return build_server(
        "sheets_mcp",
        [get_price, prepare_quote, save_quote],
        instructions="Fictional catalog and validated DOCX output.",
    )


def build_mail_server(db_dir, *, audit_path=None):
    tools = CrmTools(db_dir)

    def create_draft(identity: dict, run_id: str, quote: dict) -> dict:
        """Create a local email draft for an existing saved quote. Never sends email."""

        def draft(ident):
            form = QuoteForm.model_validate(quote)
            recipient = customer(tools._connect, form.customer_id)
            output = prepare(db_dir, ident, run_id, form, recipient, request_approval=False)
            filename = output["quote_id"] + ".docx"
            if output["status"] != "ready" or not (Path(db_dir) / "quotes" / filename).is_file():
                raise SalesError("validation_failed", "Cần lưu báo giá hợp lệ trước khi soạn email.")
            if not recipient["email"] or any(c in recipient["email"] for c in "\r\n"):
                raise SalesError("validation_failed", "Khách hàng chưa có email trong CRM.")
            data = {
                "quote_id": output["quote_id"],
                "to": recipient["email"],
                "subject": f"Báo giá Cà phê Gỗ Mộc {output['quote_id']}",
                "body": f"Chào {output['customer_name']},\nMình gửi kèm báo giá với tổng {output['total']:,} VND.",
                "attachment": filename,
                "status": "draft",
            }
            if output.get("approval_id"):
                data["approval_id"] = output["approval_id"]
            message = EmailMessage()
            message["To"] = data["to"]
            message["Subject"] = data["subject"]
            message["X-Unsent"] = "1"
            message.set_content(data["body"])
            message.add_attachment(
                (Path(db_dir) / "quotes" / filename).read_bytes(),
                maintype="application",
                subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
                filename=filename,
            )
            data["filename"] = save_file(db_dir, output["quote_id"] + ".eml", message.as_bytes())
            return data

        return sales_call(draft, identity, "mail_mcp.create_draft", run_id, audit_path=audit_path)

    return build_server("mail_mcp", [create_draft], instructions="Local email drafts only. No send tool.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", choices=["sheets", "mail"])
    parser.add_argument("--data-dir", default="var")
    args = parser.parse_args()
    builder = build_sheets_server if args.server == "sheets" else build_mail_server
    builder(args.data_dir).run("stdio")


if __name__ == "__main__":
    main()
