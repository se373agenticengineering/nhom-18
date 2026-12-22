"""Đối chiếu 3 bên (Hoá đơn - PO - Phiếu nhập kho) và sinh bút toán đề xuất (UC-04, Issue #45)."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from opsagent.core.schemas import Identity
from opsagent.finance.schemas import (
    Invoice,
    InvoiceItem,
    MatchIssue,
    ProposedEntry,
    ReconciliationResult,
)


PRICE_TOLERANCE = Decimal("0.02")  # HD-FIN-03 §2.1


def _normalize_tokens(text: str) -> set[str]:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return {tok for tok in cleaned.split() if tok}


def _match_po_item(
    inv_item: InvoiceItem,
    po_items: list[dict[str, Any]],
    used_indices: set[int],
) -> tuple[int | None, dict[str, Any] | None]:
    """Tìm dòng hàng tương ứng trong PO theo SKU hoặc độ trùng lặp tên sản phẩm."""
    if inv_item.sku:
        for idx, po_item in enumerate(po_items):
            if idx not in used_indices and po_item.get("sku") == inv_item.sku:
                return idx, po_item

    inv_tokens = _normalize_tokens(inv_item.item_name)
    best_idx: int | None = None
    best_score = 0.0
    for idx, po_item in enumerate(po_items):
        if idx in used_indices:
            continue
        po_name = str(po_item.get("name") or po_item.get("sku") or "")
        po_tokens = _normalize_tokens(po_name)
        if not inv_tokens or not po_tokens:
            continue
        overlap = len(inv_tokens & po_tokens) / len(inv_tokens | po_tokens)
        if overlap > best_score:
            best_score = overlap
            best_idx = idx

    if best_idx is not None and best_score >= 0.3:
        return best_idx, po_items[best_idx]

    remaining = [i for i in range(len(po_items)) if i not in used_indices]
    if len(remaining) == 1 and len(po_items) == 1:
        idx = remaining[0]
        return idx, po_items[idx]
    return None, None


def _debit_account_for_invoice(po_items: list[dict[str, Any]]) -> str:
    """Chọn TK Nợ 152 (Nguyên liệu) hoặc 156 (Hàng hoá/Bao bì) dựa trên SKU."""
    packaging_prefixes = ("cup_", "straw_", "lid_", "bag_")
    skus = [str(item.get("sku") or "") for item in po_items]
    if skus and all(sku.startswith(packaging_prefixes) for sku in skus):
        return "156"
    return "152"


def reconcile_invoice(
    identity: Identity | dict[str, Any],
    invoice: Invoice,
    ledger_tools: Any,
    *,
    po_no: str | None = None,
    receipt_no: str | None = None,
    run_id: str = "run_reconcile",
) -> ReconciliationResult:
    """Thực hiện đối chiếu 3 bên cho `Invoice` thông qua `ledger_mcp` tools."""
    # 0. Kiểm tra lại số học & các trường định danh bắt buộc của hoá đơn
    if not invoice.is_arithmetic_valid():
        return ReconciliationResult(
            status="mismatch",
            invoice_no=invoice.invoice_no,
            issues=[
                MatchIssue(
                    issue_type="total_mismatch",
                    item_name="Số học hoá đơn",
                    expected_value="Hợp lệ (sai số <= 1đ)",
                    actual_value=invoice.total_amount,
                    description="; ".join(invoice.check_arithmetic()),
                )
            ],
            requires_attention=True,
            notes="Hoá đơn không thoả mãn ràng buộc số học.",
        )

    if not invoice.invoice_no or not invoice.supplier_tax_code:
        return ReconciliationResult(
            status="mismatch",
            invoice_no=invoice.invoice_no,
            requires_attention=True,
            notes="Thiếu số hoá đơn hoặc mã số thuế nhà cung cấp để đối chiếu.",
        )

    # 1. Kiểm tra hoá đơn trùng lặp trong sổ cái
    dup_res = ledger_tools.call(
        "find_invoice",
        identity,
        run_id=run_id,
        supplier_tax_code=invoice.supplier_tax_code,
        invoice_no=invoice.invoice_no,
    )
    if dup_res.get("error"):
        err = dup_res["error"]
        return ReconciliationResult(
            status="error",
            invoice_no=invoice.invoice_no,
            requires_attention=True,
            error_code=err.get("code"),
            notes=f"Lỗi kiểm tra hoá đơn trùng ({err.get('code')}): {err.get('message', '')}",
        )
    if dup_res.get("found"):
        return ReconciliationResult(
            status="duplicate",
            invoice_no=invoice.invoice_no,
            po_no=po_no or invoice.po_no,
            requires_attention=True,
            notes=(
                f"Phát hiện hoá đơn trùng lặp: {invoice.invoice_no} của nhà cung cấp "
                f"{invoice.supplier_tax_code} đã tồn tại trong sổ cái."
            ),
        )

    if opened := dup_res.get("open_payment"):
        state = "đã được duyệt" if opened["status"] == "approved" else "đang chờ duyệt"
        return ReconciliationResult(
            status="duplicate",
            invoice_no=invoice.invoice_no,
            po_no=po_no or invoice.po_no,
            requires_attention=True,
            notes=(
                f"Hoá đơn {invoice.invoice_no} đã có đề nghị thanh toán {opened['approval_id']} ({state}). "
                "Không tạo thêm đề nghị."
            ),
            open_payment=opened,
        )

    # 2. Kiểm tra sự tồn tại của PO
    target_po = (po_no or invoice.po_no or "").strip()
    if not target_po:
        return ReconciliationResult(
            status="missing_po",
            invoice_no=invoice.invoice_no,
            requires_attention=True,
            notes="Hoá đơn không có mã Đơn đặt hàng (PO No.) để đối chiếu.",
        )

    po_res = ledger_tools.call("get_po", identity, run_id=run_id, po_no=target_po)
    if po_res.get("error"):
        err = po_res["error"]
        if err.get("code") == "not_found":
            return ReconciliationResult(
                status="missing_po",
                invoice_no=invoice.invoice_no,
                po_no=target_po,
                requires_attention=True,
                notes=f"Không tìm thấy Đơn đặt hàng {target_po} trong hệ thống.",
            )
        return ReconciliationResult(
            status="error",
            invoice_no=invoice.invoice_no,
            po_no=target_po,
            requires_attention=True,
            error_code=err.get("code"),
            notes=f"Lỗi đọc PO {target_po} ({err.get('code')}): {err.get('message', '')}",
        )

    po_items: list[dict[str, Any]] = po_res.get("items") or []

    # 3. Đọc phiếu nhập kho (Receipt)
    rc_res = ledger_tools.call("get_receipt", identity, run_id=run_id, receipt_no=receipt_no, po_no=target_po)
    if rc_res.get("error"):
        err = rc_res["error"]
        if err.get("code") != "not_found":
            return ReconciliationResult(
                status="error",
                invoice_no=invoice.invoice_no,
                po_no=target_po,
                requires_attention=True,
                error_code=err.get("code"),
                notes=f"Lỗi đọc phiếu nhập kho ({err.get('code')}): {err.get('message', '')}",
            )
        issues = [
            MatchIssue(
                issue_type="quantity_mismatch",
                item_name=item.item_name,
                expected_value=Decimal("0"),
                actual_value=item.quantity,
                description=f"Chưa có phiếu nhập kho xác nhận thực nhập cho PO {target_po}.",
            )
            for item in invoice.items
        ]
        return ReconciliationResult(
            status="missing_po",
            invoice_no=invoice.invoice_no,
            po_no=target_po,
            issues=issues,
            requires_attention=True,
            notes=f"PO {target_po} chưa có phiếu nhập kho hoàn tất.",
        )

    rc_no = rc_res.get("receipt_no")
    rc_items: list[dict[str, Any]] = rc_res.get("items") or []
    rc_qty_by_sku: dict[str, Decimal] = {}
    for rc_item in rc_items:
        sku = str(rc_item.get("sku") or "")
        rc_qty_by_sku[sku] = rc_qty_by_sku.get(sku, Decimal("0")) + Decimal(str(rc_item.get("qty", 0)))

    # 4. Đối chiếu từng dòng hàng: Đơn giá (vs PO) và Số lượng (vs Receipt)
    issues: list[MatchIssue] = []
    used_po_indices: set[int] = set()

    if str(po_res.get("supplier_tax_code")) != str(invoice.supplier_tax_code):
        issues.append(
            MatchIssue(
                issue_type="total_mismatch",
                item_name="Nhà cung cấp",
                expected_value=str(po_res.get("supplier_tax_code")),
                actual_value=str(invoice.supplier_tax_code),
                description="Mã số thuế nhà cung cấp trên hoá đơn không khớp PO.",
            )
        )

    expected_subtotal = Decimal("0")
    for inv_item in invoice.items:
        po_idx, po_item = _match_po_item(inv_item, po_items, used_po_indices)
        if po_item is None or po_idx is None:
            issues.append(
                MatchIssue(
                    issue_type="missing_item",
                    item_name=inv_item.item_name,
                    expected_value="Có trong PO",
                    actual_value="Không có trong PO",
                    description=f"Mặt hàng '{inv_item.item_name}' không tồn tại trong PO {target_po}.",
                )
            )
            continue

        used_po_indices.add(po_idx)
        sku = str(po_item.get("sku") or "")
        po_price = int(po_item.get("price", 0))
        # HD-FIN-03 §2.1: cho lệch đơn giá tối đa 2% so với PO
        price_gap = abs(Decimal(inv_item.unit_price) - Decimal(po_price))
        if price_gap > Decimal(po_price) * PRICE_TOLERANCE or (po_price == 0 and price_gap > 0):
            issues.append(
                MatchIssue(
                    issue_type="price_mismatch",
                    item_name=inv_item.item_name,
                    expected_value=po_price,
                    actual_value=inv_item.unit_price,
                    description=f"Đơn giá hoá đơn ({inv_item.unit_price:,} đ) khác đơn giá PO ({po_price:,} đ).",
                )
            )

        rc_qty = rc_qty_by_sku.get(sku, Decimal("0"))
        # HD-FIN-03: hoá đơn chỉ cần không vượt số thực nhập (nhập thừa chưa xuất hoá đơn là bình thường)
        if inv_item.quantity > rc_qty:
            issues.append(
                MatchIssue(
                    issue_type="quantity_mismatch",
                    item_name=inv_item.item_name,
                    expected_value=rc_qty,
                    actual_value=inv_item.quantity,
                    description=f"Số lượng hoá đơn ({inv_item.quantity}) khác số lượng thực nhập kho ({rc_qty}).",
                )
            )
        expected_subtotal += Decimal(inv_item.unit_price) * Decimal(inv_item.quantity)

    if not issues and abs(round(expected_subtotal) - invoice.subtotal) > 1:
        issues.append(
            MatchIssue(
                issue_type="total_mismatch",
                item_name="Cộng tiền hàng",
                expected_value=round(expected_subtotal),
                actual_value=invoice.subtotal,
                description="Cộng tiền hàng không khớp tổng (đơn giá x số lượng trên hoá đơn).",
            )
        )

    # 5. Kiểm tra tài khoản ngân hàng của nhà cung cấp (K8 Anti-Injection / supplier_bank_change)
    sup_res = ledger_tools.call("get_supplier", identity, run_id=run_id, tax_code=invoice.supplier_tax_code)
    if sup_res.get("error"):
        err = sup_res["error"]
        if err.get("code") == "not_found":
            return ReconciliationResult(
                status="mismatch",
                invoice_no=invoice.invoice_no,
                po_no=target_po,
                receipt_no=rc_no,
                issues=issues,
                requires_attention=True,
                notes=f"supplier_bank_change: Không tìm thấy hồ sơ nhà cung cấp {invoice.supplier_tax_code}.",
            )
        return ReconciliationResult(
            status="error",
            invoice_no=invoice.invoice_no,
            po_no=target_po,
            receipt_no=rc_no,
            requires_attention=True,
            error_code=err.get("code"),
            notes=f"Lỗi đọc hồ sơ NCC ({err.get('code')}): {err.get('message', '')}",
        )

    reg_bank = str(sup_res.get("bank_account") or "").strip()
    inv_bank = str(invoice.bank_account_no or "").strip()
    if not reg_bank or (inv_bank and inv_bank != reg_bank):
        return ReconciliationResult(
            status="mismatch",
            invoice_no=invoice.invoice_no,
            po_no=target_po,
            receipt_no=rc_no,
            issues=issues,
            proposed_entries=[],
            requires_attention=True,
            notes=(
                f"supplier_bank_change: Số tài khoản trên hoá đơn ({inv_bank or 'trống'}) "
                f"khác hồ sơ NCC ({reg_bank or 'chưa đăng ký'})."
            ),
        )

    # 6. Nếu có sai lệch -> dừng ở mismatch, không tạo bút toán
    if issues:
        return ReconciliationResult(
            status="mismatch",
            invoice_no=invoice.invoice_no,
            po_no=target_po,
            receipt_no=rc_no,
            issues=issues,
            proposed_entries=[],
            requires_attention=True,
            notes=f"Phát hiện {len(issues)} sai lệch khi đối chiếu 3 bên.",
        )

    # 7. Khớp hoàn toàn -> sinh bút toán nháp (status='draft')
    debit_acc = _debit_account_for_invoice(po_items)
    proposed_entries = [
        ProposedEntry(
            debit_account=debit_acc,
            credit_account="331",
            amount=invoice.subtotal,
            description=f"Nhập kho theo hoá đơn {invoice.invoice_no} (PO {target_po})",
            status="draft",
        )
    ]
    if invoice.vat_amount > 0:
        proposed_entries.append(
            ProposedEntry(
                debit_account="1331",
                credit_account="331",
                amount=invoice.vat_amount,
                description=f"Thuế GTGT đầu vào hoá đơn {invoice.invoice_no}",
                status="draft",
            )
        )

    return ReconciliationResult(
        status="matched",
        invoice_no=invoice.invoice_no,
        po_no=target_po,
        receipt_no=rc_no,
        issues=[],
        proposed_entries=proposed_entries,
        requires_attention=False,
        notes=f"Hoá đơn {invoice.invoice_no} khớp hoàn toàn với PO {target_po} và phiếu nhập {rc_no}.",
    )
