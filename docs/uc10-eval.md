# UC-10 · Đánh giá lịch nội dung Marketing

Chạy `python -m evals.run --uc UC-10 --no-seed` từ gốc repo. Runner lưu báo cáo
`summary.json` và trace JSONL theo từng ca trong `evals/results/<run_id>/`.

## Kết quả chạy mẫu

Lần chạy ngày 15/12/2026 đạt 16/16 ca. Mười lăm ca lịch tháng dùng KB tiếp thị thực tế
của repo, schema, validator và luồng viết lại. Phản hồi của model viết bài và
model chấm giọng văn được giả lập. Số token lấy từ model giả lập, độ trễ đo trên
máy chạy eval. Ca đầu gồm chi phí khởi tạo và nạp KB vào bộ nhớ.

| Ca | Điều kiện kiểm | Token vào | Token ra | Độ trễ |
|---|---|---:|---:|---:|
| UC10-001 | Lịch giữ đúng ngày, giờ và địa điểm của một sự kiện | 200 | 100 | 1133 ms |
| UC10-002 | Giữ đúng giá và nguồn của hai ưu đãi trùng thời gian | 300 | 150 | 50 ms |
| UC10-003 | Phát hiện sản phẩm ngoài danh mục, viết lại đúng một vòng | 300 | 150 | 80 ms |
| UC10-004 | Phát hiện ưu đãi hết hạn, viết lại đúng một vòng | 300 | 150 | 49 ms |
| UC10-005 | Đối chiếu 10 bài gắn nhãn qua schema và validator | 0 | 0 | 49 ms |
| UC10-006 | Sinh lịch tháng 11 có ưu đãi và không đưa sự kiện tháng 12 vào prompt | 200 | 100 | 45 ms |
| UC10-007 | Phát hiện và sửa giờ sự kiện sai | 300 | 150 | 49 ms |
| UC10-008 | Phát hiện và sửa chi nhánh sự kiện sai | 300 | 150 | 47 ms |
| UC10-009 | Xác minh và sửa tên sản phẩm ngoài danh mục dù mã hợp lệ | 400 | 200 | 50 ms |
| UC10-010 | Phát hiện và bỏ ưu đãi viết bằng chữ khi chưa khai báo | 300 | 150 | 47 ms |
| UC10-011 | Giữ trạng thái cần rà soát sau hai vòng khi lỗi ưu đãi vẫn còn | 300 | 150 | 64 ms |
| UC10-012 | Phát hiện và sửa giờ sự kiện viết bằng chữ | 300 | 150 | 50 ms |
| UC10-013 | Chấp nhận khoảng giờ hợp lệ viết bằng dấu gạch ngang | 200 | 100 | 49 ms |
| UC10-014 | Phát hiện và bỏ ưu đãi mua một tặng một chưa khai báo | 300 | 150 | 57 ms |
| UC10-015 | Phát hiện và bỏ ưu đãi tặng miễn phí chưa khai báo | 300 | 150 | 61 ms |
| UC10-016 | Ghi đúng hai nhãn cho hai bài lỗi trong cùng lượt kiểm | 500 | 250 | 75 ms |

Scorer lấy mã lỗi theo từng bài ngay sau lượt kiểm đầu, trước khi viết lại.
Báo cáo cũng lưu mã lỗi cuối để đối chiếu với trạng thái
`ready_for_approval` hoặc `needs_review`.

- **Phát hiện lỗi** đạt **10/10 (100%)**. Một ca được tính khi hệ thống trả ít nhất một mã lỗi.
- **Khớp nhãn** đạt **10/10 (100%)**. Một ca được tính khi đúng tầng kiểm và tập mã lỗi
  trùng chính xác với nhãn chuẩn. Báo cáo JSON giữ kết quả của từng bài.
- Cả hai tỷ lệ phải đạt **80%** để ca UC10-005 qua. Các con số trên áp dụng cho
  bộ dữ liệu gắn nhãn của repo. Chất lượng sinh lịch và giọng văn của model thật
  cần một lần đánh giá riêng.

Trace mẫu [UC10-003.jsonl](../traces/samples/UC-10/UC10-003.jsonl) ghi lịch nháp
có sản phẩm ngoài danh mục, nhãn phát hiện, lịch sau khi viết lại và số token.
