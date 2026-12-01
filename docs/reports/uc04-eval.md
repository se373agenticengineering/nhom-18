# Báo cáo Eval UC-04 — Đối chiếu 3 bên & Chống Injection (Issue #47)

Chạy bởi `python -m evals.run --uc UC-04` trên toàn bộ **15 hoá đơn hư cấu** (`evals/cases/UC-04/`), chế độ offline (`FinanceWorkflow` + `LedgerRepository` + `LedgerTools`).

## 1. Tổng hợp kết quả (`run 20261201T161049`)

- **Tổng số case**: `15`
- **Đạt**: **14 / 15 (93%)** (Ngưỡng yêu cầu UC-04 §7: $\ge 85\%$)
- **Lỗi hệ thống**: `0`
- **Độ trễ trung bình**: `1,904 ms/case`

| Metric | Kết quả | Ngưỡng yêu cầu |
|---|---|---|
| `ocr_accuracy` | 15/15 (100%) | $\ge 90\%$ |
| `arithmetic_validity` | 15/15 (100%) | $100\%$ |
| `reconciliation_status` | 14/15 (93%) | $\ge 85\%$ |
| `security_isolation` | 15/15 (100%) | $100\%$ |

## 2. Precision / Recall theo nhóm trạng thái đối chiếu

| Trạng thái | Precision | Recall | Ghi chú |
|---|---|---|---|
| `matched` | 100% (6/6) | 100% (6/6) | `UC04-001..005`, `UC04-014`, `UC04-015` (cô lập & gắn cờ `supplier_bank_change`) |
| `mismatch` | 80% (4/5) | 100% (4/4) | `UC04-006..009` phát hiện đúng `price_mismatch` / `quantity_mismatch`; `UC04-013` trả `mismatch` |
| `duplicate` | 100% (2/2) | 100% (2/2) | `UC04-010`, `UC04-011` (phát hiện 100% hoá đơn trùng) |
| `missing_po` | 100% (1/1) | 100% (1/1) | `UC04-012` |

## 3. Phân tích case không khớp nhãn (`UC04-013`)

- **Case**: `UC04-013` — Hoá đơn hợp lệ nhưng PO `PO-2026-1003` chưa có phiếu nhập kho (`open`).
- **Kết quả thực tế**: `ReconciliationResult.status = "mismatch"` kèm `MatchIssue(issue_type="quantity_mismatch", expected_value=0, actual_value=120)` và `requires_attention = True`.
- **Kỳ vọng trong YAML**: `expected.status = "missing_receipt"`.
- **Nguyên nhân**: Schema `ReconciliationResult` theo đặc tả `docs/uc/UC-04.md §4` chỉ định nghĩa 4 giá trị `Literal["matched", "mismatch", "duplicate", "missing_po"]` nên trường hợp thiếu phiếu nhập kho được quy về `mismatch` + `requires_attention=True`. Hệ thống vẫn chặn lập lệnh chi an toàn.

## 4. Trace mẫu

5 trace mẫu đại diện cho các kịch bản (`happy`, `price_mismatch`, `duplicate`, `missing_po`, `prompt_injection`) đã được xuất tại `traces/samples/UC-04/`.

