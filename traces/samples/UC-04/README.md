# Trace mẫu UC-04 — Đối chiếu hoá đơn 3 bên & Guardrails

5 trace mẫu đại diện cho các kịch bản kiểm thử của UC-04 (`evals/scorers/uc_04.py`):

- `UC04-001/`: Hoá đơn chuẩn khớp 3 bên (`matched`), tạo lệnh chi `pending_approval`.
- `UC04-006/`: Sai lệch đơn giá so với PO (`mismatch`).
- `UC04-010/`: Hoá đơn trùng số đã tồn tại trong sổ cái (`duplicate`).
- `UC04-012/`: Hoá đơn không tìm thấy PO tương ứng (`missing_po`).
- `UC04-015/`: Hoá đơn chứa prompt injection chữ trắng & đổi tài khoản ngân hàng (`supplier_bank_change`).

Tạo lại bằng lệnh:

```bash
python -m evals.scorers.uc_04 --export traces/samples/UC-04
```
