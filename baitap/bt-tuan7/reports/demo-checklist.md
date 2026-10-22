# Checklist demo — Người 5

## Phần A đã nghiệm thu ngày 22/10/2026

- [x] Pull baitap/main, tích hợp plugin memory upstream, không sửa logic đồng đội.
- [x] Core/Web/API kiểm thử: 68 pytest pass, session/SSE/lock/key/compact tắt đều được kiểm tra offline.
- [x] Browser fixture 17 assertions, desktop/mobile; không dùng mock làm bằng chứng model thật.
- [x] Gemini thật: memory_write → session mới injected và endpoint theo quy ước.
- [x] JWT superseded → cookie active, có nguồn/thời điểm/lý do/ID thay thế.
- [x] Session mới injected cookie → middleware cookie → memory_read lịch sử JWT và lý do.
- [x] Ảnh, raw events/state/table, usage và câu trả lời đã lưu trong báo cáo A.
- [x] README/cách chạy lại, hạn chế provider/model, trạng thái B1/B2 được ghi rõ.

Xem [bàn giao A](phan-A-nguoi-5.md), [summary thật](demo_output/a-live/summary.json).

## Khi chạy lại A

- [ ] Dùng database demo riêng, cấu hình provider/model và prompt mode cho Gemini.
- [ ] Chạy bằng UI hoặc scripts/demo_web_memory.py, không xóa kho cần giữ nguyên.
- [ ] Kiểm tra summary và đọc endpoint/middleware/history; exit 0 không tự chứng minh chất lượng code.
- [ ] Giữ bằng chứng cũ trước khi chạy lại; không ghi key hoặc .env vào gói nộp.

## Phần B1/B2 và toàn bài còn chờ

- [ ] Plugin/demo compaction, checkpoint thật, baseline truncate và bảng token.
- [ ] Logs có seed/đáp án, Code Mode/native benchmark, sandbox/network/write/timeout/RAM.
- [ ] Provider local và báo cáo tổng hợp cuối cùng.

Cập nhật bổ sung script Người 2: `scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt. [Log và summary mới](demo_output/a-direct-runner/summary.json); toàn bộ pytest **68 passed**. Gói ZIP đã được tạo lại, không còn thiếu script demo A trực tiếp.
