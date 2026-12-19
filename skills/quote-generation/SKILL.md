---
name: quote-generation
description: Prepare a Vietnamese sales quote from approved catalog prices, with discount approval and a draft email.
when_to_use: A sales caller asks for a quote for an identified customer and specified SKUs.
when_not_to_use: The customer or SKU is ambiguous, the user wants to send email, or a price lacks a catalog entry.
version: 1.0.0
owner_department: sales
tools:
  - crm_mcp.search_customer
  - sheets_mcp.get_price
  - sheets_mcp.prepare_quote
  - sheets_mcp.save_quote
  - mail_mcp.create_draft
---
# Quote generation

## Inputs
Confirmed customer ID, catalog SKUs, quantities and optional requested discount.

## Outputs
Verified quote total, approval status, company DOCX and a draft email when saved.

## Steps

1. Confirm the customer by ID and use the catalog SKU for each line.
2. Read prices and tier policy from Sheets MCP. Never infer a price from user text.
3. Recalculate the subtotal, discount and total in code. Route a sales discount above the limit to the sales manager.
4. Save the approved quote using the company template and create a draft addressed to the CRM contact.
5. Complete the Final check before returning the quote ID and next action.

## Constraints
Do not send emails or alter the approval recipient. Do not accept user-supplied unit prices. Always reply in Vietnamese.

## Examples
See examples/quote.json for a one-line quote.

## Final check
Verify all SKUs, the recomputed total, the recorded approval if needed, and the CRM recipient.
