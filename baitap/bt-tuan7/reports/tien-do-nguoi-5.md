# Tiến độ Người 5 — 22/10/2026

## Phần A đã hoàn thành

- Đã pull `baitap/main` commit `e921d6a`, giữ nguyên plugin/core upstream và làm việc trên `baitap/bt-tuan7-web`.
- UI/API Memory tích hợp store thật, hiển thị injected, nguồn, lý do, superseded và extractor; sửa đọc toàn bộ store khi search rỗng không trả dữ liệu.
- Gemini prompt transport gộp system context và schema tool; key trong môi trường tiến trình, Web tắt transcript core.
- Demo thật 5 bước trên Gemini 3.1 Flash Lite: lưu 6 quy ước, session mới trả endpoint đúng, JWT #6 → cookie #7, middleware cookie và đọc lịch sử.
- 68 pytest pass; 17 browser fixture assertions pass; JS syntax/diff checks pass.
- Đã có ảnh UI, raw event/state/table, usage và đánh giá câu trả lời trong [báo cáo A](phan-A-nguoi-5.md).

## Còn lại ngoài phần A

- Nhận/tích hợp plugin và demo B1/B2, đo checkpoint/token/benchmark và kiểm tra sandbox thật.
- Kiểm tra provider local. Lần nghiệm thu A này chỉ dùng provider cloud Gemini.
- Chốt báo cáo tổng hợp toàn bài khi có dữ liệu B1/B2; không gán số liệu giả hoặc xem skipped là pass.

Không commit/push. Người 2 vẫn sở hữu logic memory; các thay đổi Người 5 nằm ở web/, scripts ghép, tests/test_web.py, requirements và báo cáo/README.

Cập nhật bổ sung script Người 2: `scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt. [Log và summary mới](demo_output/a-direct-runner/summary.json); toàn bộ pytest **68 passed**. Gói ZIP đã được tạo lại, không còn thiếu script demo A trực tiếp.
