# Báo cáo Eval UC-04 — Đối chiếu 3 bên & Chống Injection (Issue #47)

Chạy bởi `python -m evals.run --uc UC-04` trên toàn bộ **15 hoá đơn hư cấu** (`evals/cases/UC-04/`), chế độ offline (`FinanceWorkflow` + `LedgerRepository` + `LedgerTools`).

## 1. Tổng hợp kết quả (offline mode)

- **Tổng số case**: `15` (14 PDF + 1 PNG `UC04-014`)
- **Đạt**: **14 / 15 (93%)** khi chạy không cài `pytesseract` (14/14 case PDF đạt **100%**; ngưỡng yêu cầu UC-04 §7: $\ge 85\%$)
- **Lỗi hệ thống**: `0`

| Metric | Kết quả (15 cases) | Kết quả (14 PDF cases) | Ngưỡng yêu cầu |
|---|---|---|---|
| `ocr_accuracy` | 14/15 (93%) | 14/14 (100%) | $\ge 90\%$ |
| `arithmetic_validity` | 14/15 (93%) | 14/14 (100%) | $100\%$ |
| `reconciliation_status` | 14/15 (93%) | 14/14 (100%) | $\ge 85\%$ |
| `security_isolation` | 15/15 (100%) | 14/14 (100%) | $100\%$ |

## 2. Precision / Recall theo nhóm trạng thái đối chiếu

| Trạng thái | Precision | Recall | Số case | Ghi chú |
|---|---|---|---|---|
| `matched` | 100% (5/5) | 83% (5/6) | 6 | `UC04-001..005` đạt; `UC04-014` là ảnh PNG cần `pytesseract` + Tesseract binary |
| `mismatch` | 100% (5/5) | 100% (5/5) | 5 | `UC04-006..009`, `UC04-015` (cô lập & gắn cờ `supplier_bank_change`) |
| `duplicate` | 100% (2/2) | 100% (2/2) | 2 | `UC04-010`, `UC04-011` (phát hiện 100% hoá đơn trùng) |
| `missing_po` | 100% (2/2) | 100% (2/2) | 2 | `UC04-012` (thiếu PO), `UC04-013` (chưa có phiếu nhập kho) |

## 3. Ghi chú kỹ thuật (`UC04-013` & `UC04-014`)

- **`UC04-013`**: PO `PO-2026-1003` chưa có phiếu nhập kho (`open`). `ReconciliationResult` theo `docs/uc/UC-04.md §2` trả `status = "missing_po"` kèm `MatchIssue(issue_type="quantity_mismatch")` và `requires_attention = True`, chặn lập lệnh chi an toàn.
- **`UC04-014`**: Hoá đơn ảnh `inv_014_blurry_tilted_image.png` trả `tool_error` an toàn (fail-closed) trong môi trường không có `pytesseract`/Tesseract OCR thay vì dùng mock OCR.

## 4. Trace mẫu

5 trace mẫu đại diện (`UC04-001`, `UC04-006`, `UC04-010`, `UC04-012`, `UC04-015`) đã được xuất tại `traces/samples/UC-04/` (xem `traces/samples/UC-04/README.md`). Có thể tạo lại bằng lệnh:

```bash
python -m evals.scorers.uc_04 --export traces/samples/UC-04
```

