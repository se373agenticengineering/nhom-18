# Fictional company source and shared database contract (#20)

All identities and transactions are fabricated. Employee aliases are preserved
from the original #20 source; contacts use reserved `.example` or `example.com`
domains. Phone and bank values are explicit `FICTIONAL-*` placeholders. Telegram
IDs are never seeded. Do not commit `.local.json`, `.env` or tokens.

## Source schema version 2 and downstream migration

This is a breaking **source schema v2** migration. Cross-owner integration for
[#19](https://github.com/se373agenticengineering/nhom-18/issues/19) between
company data ([#20](https://github.com/se373agenticengineering/nhom-18/issues/20) / PR #108)
and the internal knowledge base ([#21](https://github.com/se373agenticengineering/nhom-18/issues/21) / PR #118)
is complete: `data/kb/` documents, metadata, SKU/supplier references, and
validation checks are synchronized with the canonical v2 catalog.
Do not treat equal positions in the old/new lists as equal business identities.

| Old source key | v2 disposition / KB action |
|---|---|
| `coffee_beans_robusta`, `coffee_beans_arabica` | IDs retained; names, thresholds and cost representation changed; synced in `ops-01` & `ops-03` |
| `milk_fresh` | Retired; replaced in KB scenarios with `milk_dongxanh_1l` and `milk_thanhbinh_1l`; units changed from litre to box |
| `milk_condensed`, `sugar` | Retired, no equivalent in v2; documented as non-tracked store consumables in `ops-01` |
| `cups` | Retired; replaced with `paper_cup_medium` and `paper_cup_large` based on actual size |
| `sup_001` (Hat May coffee) | Retired; coffee scenario replacement `0000000002` (Moc Mien), synced in `ops-03` |
| `sup_002` (Sua Suong milk) | Retired; replaced with `0000000001` (Dong Xanh) and `0000000003` (Thanh Binh) in `ops-03` |
| `sup_003` (Bao bi La) | Retired; packaging replacement `0000000004` (Sinh thai Xanh), synced in `ops-03` |
| `PO-DEMO-001..006` / old receipts | Retired; examples use `PO-2026-1001..1003` and `RC-2026-1001..1002`, no one-to-one transaction mapping |
| `customers` | Adopt canonical `cust_*` CRM fixtures; names/tiers aligned with `sales-01` / `sales-02` |

These are explicit scenario replacements, never transparent aliases. Both
`scripts/seed.py` and `scripts/validate_kb.py` verify cross-dataset consistency
between `data/company/` and `data/kb/`.
The original employee aliases, departments, roles, branches and manager IDs are
preserved, so current HR fixture identity references remain consistent.

## One source and one loader

`scripts/seed.py` is the only loader. `scripts/company_schema.py` defines the
canonical schema. Every source is a UTF-8 JSON list named after its table,
including the single-record `company.json`. No competing YAML employee list or
hard-coded seed rows remain. We adopted the five-database schema from PR #106
snapshot `700f7ce6afba637736b74b348b12e5eafdc42916` and migrated its fixture
rows to JSON, enriching its employees with #20 aliases, roles, branches and direct
managers. This is a compatibility resolution in #108; PR #106/#107 have not been
merged or approved by this change. Their eventual merge must retain this loader
and these JSON inputs rather than restore a competing seed implementation.

The normalized fixture has 35 employees, 6 departments, 7 locations, 8 items,
48 stock rows, 3 purchase orders and 2 receipts. These replace the previous
6-item/6-PO catalog to agree with the shared UC-01/03/04 seed. IDs used in core
fixtures, including `emp_012` (zero leave) and `emp_017`, remain available.

| Source / old #108 name | Canonical table / consumers |
|---|---|
| `employees` | `hr.db.employees`: shared #106 columns plus `manager_id`; `telegram_id` remains NULL |
| `company`, `branches`, `departments` | Organization reference snapshots in HR, ledger and inventory |
| `items.min_stock` | `inventory.db.items.min_stock_level`; 8 canonical item SKUs |
| `suppliers.supplier_id` | `suppliers.tax_code` (fabricated `000000000*`), referenced by `supplier_tax_code` |
| `purchase_orders`, `purchase_order_lines` | `purchase_orders` with `items_json` containing `sku`, `qty`, `price`, `amount`; `branch` added |
| `goods_receipts`, `goods_receipt_lines` | `receipts` with `receipt_date`, `items_json` (`sku`, `qty`, `status`) and `branch` |
| `purchase_orders`, `receipts`, `suppliers` | Identical snapshots in BOTH `ledger.db` and `inventory.db`; inventory tools can read local receipts |
| `payroll`, `leave_balance`, `leave_requests`, `shifts`, `attendance` | Shared HR seed schema in `var/hr.db` |
| `invoices`, `entries`, `payment_requests` | Ledger seed; payment requests can only be `pending_approval`, no money-moving tool |
| `customers`, `orders` | CRM seed |
| `approvals` | Shared approval queue seed in `approvals.db` |

The runtime UC-03 workflow uses its own persistent `var/uc03/hr.db` and runtime
fixtures (tasks #36/#37); do not point this destructive development seed at that
folder. This seed writes only the five managed filenames in the selected output
folder, warns about other `*.db` files and leaves them intact.

The canonical roles match the shared Identity contract and registry (#104/#107):
`staff`, `manager`, `director`, `admin`. Six departments follow the shared contract.
Director `emp_001` is administratively attached to `ops` at HQ but holds executive
role `director`; this does not make that identity ops staff. Department heads
must belong to their department; `departments.ops.manager_id` is `emp_009`.
Direct manager links remain in `employees.manager_id`, including branch managers.

## Validation and reproducibility

```sh
python scripts/seed.py --output var/demo
python -m pytest tests/test_seed.py tests/test_company_seed.py
```

`--source` / `COMPANY_DATA_DIR` select a complete JSON source, `--output` / `DB_DIR`
select output. The default snapshot is `company.as_of = 2026-10-28`. When supplied,
`OPSAGENT_TODAY` must be an ISO date equal to that snapshot; changing the simulated
anchor requires regenerating source fixtures explicitly. Historical dates must
not exceed the snapshot. Shift schedules and pending leave dates can be future
dates by design. Seed never depends on the host clock or network.

All inputs, foreign keys, columns, roles/statuses/tier, management hierarchy,
department heads, reserved contacts, historical ISO dates, procurement quantities,
PO status and recipient ownership are checked before any file is replaced. Every
SKU has stock in all six inventory locations (5 stores plus warehouse). Stock is
an opening snapshot, not a sum to replay from receipts. Both content and SQLite
byte hashes remain identical on repeat runs. All five outputs are staged before
replacement; invalid input leaves existing outputs untouched. A filesystem crash
during replacement is outside transactional guarantees across separate files.

## Local Telegram identity resolution

A gateway/identity adapter can call
`scripts.company_identity.resolve_telegram_identity(channel_user_id, mapping_path)`
with explicit ignored `data/company/telegram_mapping.local.json`. This resolver
reads `mappings`, finds the employee in validated JSON, and returns shared Identity
fields: `user_id` (the `employee_id` primary key), `department`, `role`, `branch`, `channel`, `channel_user_id`.
Roles come from the employee source, never from caller-supplied mapping values.
Unknown/inactive employees fail closed. The gateway must obtain user ID from its
authenticated Telegram update; this lookup alone is not authentication.

`telegram_mapping.example.json` intentionally contains a placeholder. The test
resolves its placeholder key to `emp_003`/`staff` without any real Telegram ID.
Actual gateway wiring is tracked in [#59](https://github.com/se373agenticengineering/nhom-18/issues/59)
and [#64](https://github.com/se373agenticengineering/nhom-18/issues/64), Phase 3.

## Use-case data follow-up

The shared source already includes UC-03 exhausted leave (`emp_012`) and pending
approval, plus UC-04 PO-2026-1002: 100 ordered, 95 received with status `partial`.
Detailed HR cases and eval belong to [#36](https://github.com/se373agenticengineering/nhom-18/issues/36)
and [#40](https://github.com/se373agenticengineering/nhom-18/issues/40).
Further UC-04 fixtures remain tracked by [#16](https://github.com/se373agenticengineering/nhom-18/issues/16)
(shared seed scope); see the finance owners before modifying their workflow data.

Embedded procurement `items_json` is a nonempty list of objects. PO lines require
`sku`, positive finite numeric `qty`, and finite nonnegative numeric `price`;
optional fields are string `name` and numeric `amount` equal to qty * price.
Receipt lines require `sku` and positive finite numeric `qty`, with optional string
`status`. Other keys are rejected. Boolean/string quantities, NaN/infinity,
unknown SKUs, duplicate SKUs within a document and malformed structures fail with
`ValueError` before any output is staged. These constraints preserve the richer
#106 line descriptions without accepting arbitrary nested schema changes.
