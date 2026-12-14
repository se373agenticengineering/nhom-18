# UC-10 · Đánh giá lịch nội dung Marketing

Chạy `python -m evals.run --uc UC-10 --no-seed` từ gốc repo. Runner lưu báo cáo
`summary.json` và trace JSONL theo từng ca trong `evals/results/<run_id>/`.

## Kết quả chạy mẫu

Lần chạy ngày 14/12/2026 đạt 5/5 ca. Bốn ca lịch tháng dùng KB tiếp thị thực tế
của repo, schema, validator và luồng viết lại. Phản hồi của model viết bài và
model chấm giọng văn được giả lập. Số token lấy từ model giả lập, độ trễ đo trên
máy chạy eval. Ca đầu gồm chi phí khởi tạo và nạp KB vào bộ nhớ.

| Ca | Điều kiện kiểm | Token vào | Token ra | Độ trễ |
|---|---|---:|---:|---:|
| UC10-001 | Lịch giữ đúng ngày, giờ và địa điểm của một sự kiện | 200 | 100 | 1.901 ms |
| UC10-002 | Giữ đúng giá và nguồn của hai ưu đãi trùng thời gian | 300 | 150 | 102 ms |
| UC10-003 | Phát hiện sản phẩm ngoài danh mục, viết lại đúng một vòng | 300 | 150 | 131 ms |
| UC10-004 | Phát hiện ưu đãi hết hạn, viết lại đúng một vòng | 300 | 150 | 106 ms |
| UC10-005 | Đối chiếu 10 bài gắn nhãn qua schema và validator | 0 | 0 | 78 ms |

- **Phát hiện lỗi** đạt **10/10 (100%)**. Một ca được tính khi hệ thống trả ít nhất một mã lỗi.
- **Khớp nhãn** đạt **10/10 (100%)**. Một ca được tính khi đúng tầng kiểm và tập mã lỗi
  trùng chính xác với nhãn chuẩn. Báo cáo JSON giữ kết quả của từng bài.
- Cả hai tỷ lệ phải đạt **80%** để ca UC10-005 qua. Các con số trên áp dụng cho
  bộ dữ liệu gắn nhãn của repo. Chất lượng sinh lịch và giọng văn của model thật
  cần một lần đánh giá riêng.

Trace mẫu [UC10-003.jsonl](../traces/samples/UC-10/UC10-003.jsonl) ghi lịch nháp
có sản phẩm ngoài danh mục, nhãn phát hiện, lịch sau khi viết lại và số token.
