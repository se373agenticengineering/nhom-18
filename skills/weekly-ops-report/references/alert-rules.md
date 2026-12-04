# Alert rules for the commentary

Use these rules to choose what is worth mentioning. They select points; they never create numbers.

1. Revenue: name the branch with the highest and the lowest revenue in revenue_by_branch when there are two or more branches.
2. Top items: name the first item of top_items and its quantity.
3. Stock: when stock_below_min has items, name the branch that has the most items below minimum, then the item with the lowest quantity.
4. Leave: when staff_on_leave has entries, say how many people are on approved leave in the window and name the earliest start date.
5. Payables: when payables_due has invoices, say the total amount and the earliest due date; remind that the due date is approximate when approximate is true.
6. Missing or denied: always name the metric and say its figures are unavailable ("không có số liệu" or "không có quyền xem"); do not guess.
7. When every list is empty, say that nothing needs attention in one sentence.

Number format: copy figures exactly, with Vietnamese thousands separators for money (3.500.000đ). Do not round, convert units or add percentages.
