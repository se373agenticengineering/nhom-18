# Three-Way Reconciliation Rules (UC-04)

1. **Arithmetic Invariants (<= 1 VND tolerance)**
   - `sum(item.amount for item in items) == subtotal`
   - `abs(round(subtotal * vat_rate) - vat_amount) <= 1`
   - `abs((subtotal + vat_amount) - total_amount) <= 1`

2. **Duplicate Detection**
   - Query `ledger_mcp.find_invoice(supplier_tax_code, invoice_no)`.
   - If found, stop immediately with `status="duplicate"`, `requires_attention=True`, and empty `proposed_entries`.

3. **PO & Receipt Matching**
   - Missing PO -> `status="missing_po"`, `requires_attention=True`.
   - Missing Receipt -> `status="mismatch"` with `quantity_mismatch` (`expected=0`).
   - Line-level unit price != PO unit price -> `MatchIssue(issue_type="price_mismatch", ...)`.
   - Line-level quantity != Receipt received quantity -> `MatchIssue(issue_type="quantity_mismatch", ...)`.

4. **Draft Entries & Approval Threshold**
   - When `status="matched"`:
     - Debit `152` (raw materials) or `156` (packaging/goods), Credit `331` for `subtotal`.
     - Debit `1331` (VAT), Credit `331` for `vat_amount` (if > 0).
     - All entries must have `status="draft"`.
   - Payment approval limit:
     - `total_amount <= 20,000,000` VND -> `department="finance", role="manager"` (`emp_004`).
     - `total_amount > 20,000,000` VND -> `role="director"` (`emp_001`).
