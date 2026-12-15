# UC-10 · Đánh giá lịch nội dung Marketing

Chạy `python -m evals.run --uc UC-10 --no-seed` từ gốc repo. Runner lưu báo cáo
`summary.json` và trace JSONL theo từng ca trong `evals/results/<run_id>/`.

## Kết quả chạy mẫu

Lần chạy ngày 15/12/2026 đạt 10/10 ca. Chín ca lịch tháng dùng KB tiếp thị thực tế
của repo, schema, validator và luồng viết lại. Phản hồi của model viết bài và
model chấm giọng văn được giả lập. Số token lấy từ model giả lập, độ trễ đo trên
máy chạy eval. Ca đầu gồm chi phí khởi tạo và nạp KB vào bộ nhớ.

| Ca | Điều kiện kiểm | Token vào | Token ra | Độ trễ |
|---|---|---:|---:|---:|
| UC10-001 | Lịch giữ đúng ngày, giờ và địa điểm của một sự kiện | 200 | 100 | 1.102 ms |
| UC10-002 | Giữ đúng giá và nguồn của hai ưu đãi trùng thời gian | 300 | 150 | 116 ms |
| UC10-003 | Phát hiện sản phẩm ngoài danh mục, viết lại đúng một vòng | 300 | 150 | 110 ms |
| UC10-004 | Phát hiện ưu đãi hết hạn, viết lại đúng một vòng | 300 | 150 | 118 ms |
| UC10-005 | Đối chiếu 10 bài gắn nhãn qua schema và validator | 0 | 0 | 113 ms |
| UC10-006 | Sinh lịch tháng 11 có ưu đãi và không đưa sự kiện tháng 12 vào prompt | 200 | 100 | 108 ms |
| UC10-007 | Phát hiện và sửa giờ sự kiện sai | 300 | 150 | 110 ms |
| UC10-008 | Phát hiện và sửa chi nhánh sự kiện sai | 300 | 150 | 113 ms |
| UC10-009 | Xác minh và sửa tên sản phẩm ngoài danh mục dù mã hợp lệ | 400 | 200 | 224 ms |
| UC10-010 | Phát hiện và bỏ ưu đãi viết bằng chữ khi chưa khai báo | 300 | 150 | 62 ms |

- **Phát hiện lỗi** đạt **10/10 (100%)**. Một ca được tính khi hệ thống trả ít nhất một mã lỗi.
- **Khớp nhãn** đạt **10/10 (100%)**. Một ca được tính khi đúng tầng kiểm và tập mã lỗi
  trùng chính xác với nhãn chuẩn. Báo cáo JSON giữ kết quả của từng bài.
- Cả hai tỷ lệ phải đạt **80%** để ca UC10-005 qua. Các con số trên áp dụng cho
  bộ dữ liệu gắn nhãn của repo. Chất lượng sinh lịch và giọng văn của model thật
  cần một lần đánh giá riêng.

Trace mẫu [UC10-003.jsonl](../traces/samples/UC-10/UC10-003.jsonl) ghi lịch nháp
có sản phẩm ngoài danh mục, nhãn phát hiện, lịch sau khi viết lại và số token.
