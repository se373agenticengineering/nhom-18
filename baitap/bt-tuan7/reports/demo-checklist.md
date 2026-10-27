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

## Tích hợp toàn bài ngày 27/10/2026

- [x] Plugin/demo compaction đã có trong cây mã, không còn là stub.
- [x] Generator logs, Code Mode/native plugin và sandbox đã có trong cây mã.
- [x] Tổng hợp benchmark bàn giao; chạy UI B2 mới với Gemini thật và chạy lại sáu thử nghiệm bảo mật Docker thật.
- [x] Web offline 33 tests passed; browser fixture 33 checks pass.
- [x] Toàn bộ pytest cuối: **120 passed, 1 skipped, 271 warnings**, 119,51 giây, exit 0. Docker tests đều chạy; skip duy nhất symlink do quyền Windows. [Log cuối](demo_output/ui-live-2026-10-27/pytest-final.txt).
- [x] Ngoại lệ sửa timeout test đã được người dùng cho phép: output/lỗi thông thường 15 giây, vòng lặp vô hạn giữ 3 giây, production không đổi. Test lỗi trước đó chạy riêng đã pass.
- [x] Browser fixture 33 checks, không có page errors: Memory 17, core/context/stream/cancelled 13, light/dark/mobile 3. Có ảnh và JSON fixture ngày 27/10.
- [x] B1 offline FakeClient chạy compaction và baseline trên dữ liệu tạm, lưu JSON/log; không dùng làm bằng chứng chất lượng model.
- [x] README/báo cáo cập nhật trạng thái tích hợp và phân biệt bằng chứng lịch sử với kiểm tra mới.
- [x] Checkpoint B1 thật, recall không đọc lại log, auto 6259 → 4464 và 4768 → 2672; ghi cả manual tăng 4594 → 4617.
- [x] Chạy đủ 5 bước UI ở mục 5 của spec với model thật, có ảnh/raw events core/A/B1/B2.
- [x] B2 native và Code Mode gọi tool thành công; Code Mode đếm đúng 152, native đếm sai 14, giữ nguyên kết quả đo.
- [x] Sáu thử nghiệm sandbox thật: network, ghi log, helper traversal, shadow, timeout, RAM.
- [x] Đối chứng B1 model thật có JSON/log: compaction nhớ TTL/retry, baseline bỏ TTL. Baseline bước 6 lỗi 429 được giữ nguyên, không khẳng định hoàn thành cả lượt.
- [ ] Chạy lại cả bốn câu benchmark B2 với Gemini hiện tại (lần UI mới chỉ câu service nhiều ERROR nhất; bảng bốn câu bàn giao vẫn giữ riêng).
- [ ] Provider local.

Người dùng đã cấp Gemini key và yêu cầu tạo `.env` được ignore; Docker Desktop Linux đã chạy và image đã build. Kiểm tra text trong web/reports/tests không thấy key thật ngoài `.env`. Xem [đối chiếu đủ 8 tiêu chí UI](ui-task-verification.md) và [nghiệm thu live](ui-live-acceptance.md). Không dùng fixture hoặc câu trả lời native sai làm bằng chứng chất lượng đạt.

`scripts/demo_memory.py` đã chạy Gemini thật qua `demo_all.py --only memory`, exit 0, đủ 5 bước và 16 kiểm tra đạt ở bàn giao ngày 22/10. [Log và summary lịch sử](demo_output/a-direct-runner/summary.json); gói ZIP A lịch sử chưa chứa các thay đổi tích hợp mới.
