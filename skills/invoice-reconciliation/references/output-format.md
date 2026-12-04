# Output Format (`ReconciliationResult`)

```json
{
  "status": "matched | mismatch | duplicate | missing_po",
  "invoice_no": "INV-2026-001",
  "po_no": "PO-2026-1001",
  "receipt_no": "RC-2026-1001",
  "issues": [
    {
      "issue_type": "price_mismatch | quantity_mismatch | missing_item | total_mismatch",
      "item_name": "string",
      "expected_value": "int | Decimal | string",
      "actual_value": "int | Decimal | string",
      "description": "string"
    }
  ],
  "proposed_entries": [
    {
      "entry_id": "string | null",
      "debit_account": "152 | 156 | 1331",
      "credit_account": "331",
      "amount": 3200000,
      "description": "string",
      "status": "draft"
    }
  ],
  "requires_attention": false,
  "notes": "Vietnamese summary"
}
```
