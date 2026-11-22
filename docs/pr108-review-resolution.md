# PR #108 review resolution

Review: CallMeeTiiu, 2026-11-02. These changes require a new review/approval; no
approval or main merge is implied. Latest main was merged into the PR branch.

| Point | Resolution / evidence |
|---|---|
| 1: competing seed | One JSON loader adopts #106 canonical 5-DB schema, preserves company employee metadata, migrates all runtime fixture rows to JSON. Original `tests/test_seed.py` copied unchanged from #106 and run beside company suite. README migration table documents names/columns. |
| 2: Identity | Canonical roles match #104/#107; NULL seeded Telegram IDs, explicit local resolver. `test_example_mapping_resolves_identity_and_trusts_source_role` resolves example to employee/role and rejects unknown mappings. |
| 3: inventory receipts | Inventory contains canonical `receipts`, `purchase_orders`, `suppliers` and reference tables. Complete-and-repeatable test counts every configured table in every DB. |
| 4: organization | Keep six contract departments; document director's executive role/HQ administrative ops membership. `department_manager` rejects a head from another department. |
| 5: errors | Validate table shape/schema before dereferencing. `receipt_po_missing` and `missing_column` raise ValueError while preserving every old DB. |
| 6: UC fixtures | Include exhausted leave and quantity mismatch now; README links #36/#40/#16 for follow-up scope. Add those links to PR body. |
| 7: text | UTF-8 test checks replacement characters and mojibake, permits question marks. |
| 8: enums | SQLite CHECKs on employee status/role, PO status and customer tier. Three invalid enum mutations must raise ValueError without output changes. |
| 9: dates | `date.fromisoformat`, strict canonical ISO string and <= company.as_of for historical records. `invalid_date` / `future_date` regressions. Future schedules/leave explicitly documented. |
| 10: business rules | Branch/warehouse recipient, exact PO received/partial/open status, all-six-location stock coverage. `received_by`, `po_received_status`, `stock_coverage` regressions. |
| 11: stale DB | Warn and retain unmanaged files, verified by stale.db preservation test. |

Dependency snapshot: #106 `700f7ce6afba637736b74b348b12e5eafdc42916`, not merged into main.
The reviewer must coordinate retaining this canonical JSON loader when #106 lands;
its old YAML loader cannot replace this file. No changes were pushed to #106/#107.

Validation commands and their final output are recorded in the PR update.

## Cross-owner integration (#19)

Source schema v2 replaces old catalog IDs. README has the complete migration map,
including retired SKUs without equivalents and supplier replacements that are NOT
identity aliases. PR #118 (#21) updated `data/kb/` content (`ops-01`, `ops-03`)
to match the 8 canonical SKUs in `items.json` and 4 suppliers in `suppliers.json`,
and cross-dataset consistency checks now verify both `data/company/` and `data/kb/`
to complete #19.

Nested procurement follow-up: validate PO/receipt items_json object shape, required
and optional documented fields, finite numeric values, SKU references and duplicate
lines before arithmetic. Parameter regressions reject missing fields, null/object
payloads, nonobject lines, malformed JSON, string/bool/nonfinite quantities,
unknown SKUs and invalid price while preserving all existing database bytes.
