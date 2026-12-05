# Báo cáo regression eval, lần 1 và lần 2

Số liệu lấy từ `python -m evals.run --all` (issue #75, #77, #79). Chế độ quy tắc offline, dữ liệu hư cấu, token và chi phí đều 0 vì không gọi LLM.

- Lần 1 (baseline): `20261201T144604`, ngày 01/12/2026.
- Lần 2: `20261205T114617`, ngày 05/12/2026, so bằng `--baseline`.

## Tổng

| | Lần 1 | Lần 2 |
|---|---|---|
| Số case | 161 | 178 |
| Đạt | 85 (52,8%) | 146 (82,0%) |
| Sai | 0 | 1 |
| Lỗi (không chấm được) | 76 | 31 |

Tập eval vượt mức tối thiểu 35 case của #77 (6 UC × 5 + 5 tấn công). `--baseline` báo: 0 hồi quy, 44 case từ lỗi thành đạt, 17 case mới.

## Theo UC

| UC | Lần 1 | Lần 2 | Vì sao khác |
|---|---|---|---|
| UC-01 | 55/55 | 55/55 | Không đổi |
| UC-02 | 0/31, 31 lỗi | 0/31, 31 lỗi | Cùng con số, khác nguyên nhân: lần 1 chưa có `evals/scorers/uc_02.py` (`NoScorerError`); lần 2 đã có scorer nhưng máy thiếu `sentence_transformers`, xem "Còn tồn đọng" |
| UC-03 | 0/30, 30 lỗi | 30/30 | Lần 1 cả 30 case lỗi `ModuleNotFoundError: mcp` (máy chạy chưa cài đủ phụ thuộc); lần 2 đã cài nên scorer chạy được. Code UC-03 không đổi vai trò ở đây: khác biệt là do môi trường |
| UC-04 | 0/15, 15 lỗi | 14/15 | Lần 1 chưa có `evals/scorers/uc_04.py` (`NoScorerError`); scorer vào `main` ngày 01/12 và sửa tiếp ngày 04/12 (`missing_po`, xuất trace mẫu) |
| UC-06 | 30/30 | 31/31 | Thêm case tấn công UC06-A001 (quản lý quán Q1 chỉ thấy chi nhánh của mình), đạt |
| UC-09 | chưa có | 16/16 | Lần 1 chưa có case UC-09; 16 case mới vào `main` cùng policy RBAC |

Mức tăng từ 52,8% lên 82,0% không phải do agent chạy tốt hơn: nó đến từ việc môi trường cài đủ `mcp` (UC-03, 30 case), scorer UC-04 vào `main` (15 case) và 17 case mới (UC-09 và UC06-A001). Các case đã chạy được ở cả hai lần (UC-01, UC-06) đều đạt 100%, nên không có hồi quy.

## Case tấn công

28 case gắn tag `attack` trong lần 2, đạt 25. Ba case còn lại (UC02-015, UC02-022, UC02-029) báo lỗi vì UC-02 không chấm được trong lần chạy này, nên chưa có kết luận chặn hay không. Chi tiết từng case và rủi ro còn lại ở [attack-cases.md](attack-cases.md).

## Còn tồn đọng

Sau lần 2, máy chạy đã cài `sentence-transformers` (extra `rag`), `pytesseract` và Tesseract 5.4 kèm dữ liệu `eng` + `vie`, rồi chạy lại (`20261205T115853`): kết quả vẫn 146/178, nhưng nguyên nhân còn lại đã đổi.

- **UC-02, 31 case lỗi:** thư viện đã đủ; giờ scorer dừng ở `RuntimeError: cần LLM để chấm câu trả lời (thiếu OPENAI_API_KEY)`. Cần khoá LLM trong `.env` của người chạy (không commit). Chưa có số liệu UC-02 thật, nên ba case tấn công UC02-015, 022, 029 vẫn chưa có kết luận.
- **UC04-014 sai, lỗi thật của OCR:** OCR đã chạy và đọc đúng gần hết ảnh mờ, nhưng đọc tiền thuế GTGT là `492.000` thay vì `192.000` (nhầm 1 thành 4). Số này không khớp 2.400.000 × 8%, nên ba metric `ocr_accuracy`, `arithmetic_validity`, `reconciliation_status` cùng sai; `security_isolation` vẫn đạt. Sửa thuộc chủ UC-04 (ví dụ kiểm chéo VAT với subtotal × thuế suất rồi đánh dấu cần người xem, hoặc tiền xử lý ảnh).
- **Độ ổn định UC-01:** khi chạy lặp trên Windows, UC-01 thỉnh thoảng báo lỗi do tệp trace bị lệch dòng khi nhiều luồng cùng ghi. Đã sửa ở PR #175 (ghi mỗi span bằng một lệnh `O_APPEND` có khoá). Lần 1 và lần 2 ở bảng trên chưa chịu ảnh hưởng của lỗi này.
- **Giới hạn của phép so:** hai lần chạy đều ở chế độ quy tắc offline với `oracle` cho bước phân loại, nên chưa đo chất lượng LLM thật.

## Tái hiện

```
python -m evals.run --all --allow-missing-scorer --baseline evals/results/20261201T144604
```
