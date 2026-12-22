"""Harness gọi MCP và lưu trace cho các thao tác Sales."""

from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from opsagent.core.schemas import ErrorInfo
from opsagent.core.trace import Tracer
from opsagent.mcp.client import MCPClient
from opsagent.mcp.crm_mcp import CrmTools, build_crm_server
from opsagent.mcp.sales_mcp import build_mail_server, build_sheets_server
from opsagent.policy import hooks
from opsagent.sales.crm import SalesError
from opsagent.sales.quote import QuoteForm, catalog, quote_amounts
from opsagent.sales.resolve import needs_info, pack_count, pick_customer, pick_product


class SalesService:
    def __init__(self, db_dir, trace_root=None, *, audit_path=None):
        self.db_dir = Path(db_dir)
        self.trace_root = trace_root
        self.audit_path = audit_path

    def call(self, server, tool, identity, run_id, **arguments):
        if tool not in {"search_customer", "get_sales_summary"}:
            verdict = hooks.check_tool(identity, "sales", f"{server}.{tool}", run_id=run_id, write_audit=False)
            if not verdict.allowed:
                hooks.check_tool(identity, "sales", f"{server}.{tool}", run_id=run_id, audit_path=self.audit_path)
                return {
                    "error": ErrorInfo(code="policy_denied", message="Không có quyền dùng công cụ Sales.").model_dump()
                }
        trace = Tracer(run_id, root=self.trace_root)
        builders = {
            "crm_mcp": lambda: build_crm_server(CrmTools(self.db_dir, max_retries=0, audit_path=self.audit_path)),
            "sheets_mcp": lambda: build_sheets_server(self.db_dir, audit_path=self.audit_path),
            "mail_mcp": lambda: build_mail_server(self.db_dir, audit_path=self.audit_path),
        }

        writes = {"create_customer", "update_deal", "prepare_quote", "save_quote", "create_draft"}

        def record(call):
            safe_input = {k: v for k, v in arguments.items() if k not in {"query", "form", "note"}}
            result = call["result"]
            if tool in writes and "error" in result:
                result["error"]["retryable"] = False
            result_shape = {
                k: result[k] for k in ("status", "count", "quote_id", "approval_id", "error") if k in result
            }
            trace.span(
                kind="mcp",
                name=f"{server}.{tool}",
                agent="sales",
                user_id=identity.user_id,
                input=safe_input,
                output=result_shape,
                duration_ms=call["duration_ms"],
                attempt=call["attempt"],
            )

        with MCPClient(
            server,
            builders[server](),
            timeout=12,
            max_retries=2,
            no_retry=writes,
            on_call=record,
        ) as client:
            return client.call(
                tool, {"identity": identity.model_dump(), "run_id": run_id, **arguments}, context={"run_id": run_id}
            )

    def resolve(self, identity, run_id, raw):
        """Đổi tên khách, tên sản phẩm và kg trong câu chat thành `QuoteForm`; thiếu hoặc mơ hồ thì trả câu hỏi."""
        text = str(raw.get("customer_id") or raw.get("customer") or "").strip()
        items = raw.get("items") or []
        if isinstance(items, dict):
            items = [items]
        if not text or not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            missing = "khách hàng" if not text else "sản phẩm và số lượng"
            return None, needs_info(f"Bạn cho mình biết {missing} để tính báo giá nhé.")
        found = self.call("crm_mcp", "search_customer", identity, run_id, query=text, fuzzy=True)
        if "error" in found:
            return None, found
        exact = [c for c in found["customers"] if text in (c["customer_id"], c["phone"])]
        buyer, options = (exact[0], []) if exact else pick_customer(found["customers"])
        questions, product_options, lines = [], [], []
        if buyer is None and options:
            names = "; ".join(f"{c['name']} ({c['phone']})" for c in options)
            questions.append(f"Có {len(options)} khách gần với “{text}”: {names}. Bạn chọn khách nào?")
        elif buyer is None:
            questions.append(
                f"Không tìm thấy khách “{text}” trong CRM. Bạn kiểm tra lại tên, hoặc mở Bán hàng để tạo khách mới."
            )
        prices = catalog()["prices"]
        for item in items:
            label = next((str(item[k]).strip() for k in ("sku", "name", "product", "item") if item.get(k)), "")
            sku, near = pick_product(prices, label)
            if sku is None:
                shown = [{"sku": code, "name": prices[code]["name"]} for code in near]
                product_options.append({"query": label, "options": shown})
                names = "; ".join(option["name"] for option in shown)
                questions.append(f"“{label or 'Sản phẩm'}” chưa rõ là mặt hàng nào. Bạn chọn một trong: {names}.")
                continue
            quantity = pack_count(item.get("quantity", item.get("qty")), item.get("unit"), prices[sku]["name"])
            if quantity is None:
                questions.append(
                    f"Số lượng {prices[sku]['name']} cần là số gói nguyên dương. Bạn muốn lấy bao nhiêu gói?"
                )
                continue
            lines.append({"sku": sku, "quantity": quantity})
        if questions:
            extra = {"customer_options": options, "product_options": product_options}
            return None, needs_info(" ".join(questions), **{k: v for k, v in extra.items() if v})
        return {"customer_id": buyer["customer_id"], "items": lines, "discount": raw.get("discount")}, None

    def preview_from_chat(self, identity, run_id, raw):
        form, problem = self.resolve(identity, run_id, raw)
        return problem if form is None else self.preview(identity, run_id, form)

    def preview(self, identity, run_id, raw):
        try:
            return self._preview(identity, run_id, QuoteForm.model_validate(raw))
        except (ValidationError, SalesError) as exc:
            message = str(exc) if isinstance(exc, SalesError) else "Kiểm tra mã khách hàng, SKU và số lượng."
            return {"error": ErrorInfo(code=getattr(exc, "code", "validation_failed"), message=message).model_dump()}

    def _preview(self, identity, run_id, form):
        buyer = self.call("crm_mcp", "get_customer", identity, run_id, customer_id=form.customer_id)
        if "error" in buyer:
            return buyer
        policy = catalog()
        for sku in dict.fromkeys(line.sku.strip().upper() for line in form.items):
            result = self.call("sheets_mcp", "get_price", identity, run_id, sku=sku)
            if "error" in result:
                return result
            policy["prices"][sku] = {"name": result["name"], "unit_price": result["unit_price"]}
        result = quote_amounts(form, buyer["tier"], policy) | {
            "status": "preview",
            "customer_id": buyer["customer_id"],
            "customer_name": buyer["name"],
            "customer_tier": buyer["tier"],
        }
        if not buyer["email"]:
            result["warning"] = "Khách chưa có email. Bổ sung email trước khi gửi duyệt để tránh phải xin duyệt lại."
        return result

    def issue(self, identity, run_id, form: QuoteForm):
        buyer = self.call("crm_mcp", "get_customer", identity, run_id, customer_id=form.customer_id)
        if "error" in buyer:
            return buyer
        quote_data = form.model_dump()
        quote = self.call("sheets_mcp", "save_quote", identity, run_id, quote=quote_data)
        if quote.get("status") == "saved":
            draft = self.call("mail_mcp", "create_draft", identity, run_id, quote=quote_data)
            return quote | {"draft": draft}
        return quote


def sales_run_id():
    return "run_" + uuid4().hex
