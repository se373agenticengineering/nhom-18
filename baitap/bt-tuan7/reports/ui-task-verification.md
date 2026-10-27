# Đối chiếu nhiệm vụ Web UI — 27/10/2026

Nguồn yêu cầu: [UI-demo-baocao.md](../docs/tasks/UI-demo-baocao.md), đặc biệt mục 9. Không commit/push; không thay logic `agent/`, `memory/`, `context/`, `codemode/`. Người dùng đã cho phép hai ngoại lệ: tạo `.env` cục bộ được ignore và sửa timeout riêng trong `tests/test_codemode.py`; không đổi sandbox production. Báo cáo giữ riêng bằng chứng lịch sử, benchmark bàn giao và kiểm tra mới.

## Kết quả kiểm tra

- **Kết quả cuối: 120 passed, 1 skipped, 271 warnings trong 119,51 giây, exit 0.** Docker tests đều đã thực thi; skip duy nhất `test_sdk_symlink_out_blocked` do Windows thiếu quyền tạo symlink. [Log kết quả cuối](demo_output/ui-live-2026-10-27/pytest-final.txt) lưu phần kết quả cuối lệnh, không gồm toàn bộ các dòng tiến độ trước đó.
- Diagnostic trước sửa: 119 passed/1 failed/1 skipped do startup container vượt timeout test KeyError 3 giây. Theo ngoại lệ người dùng chấp thuận, test output/lỗi thông thường dùng 15 giây, test vòng lặp vô hạn giữ 3 giây; production không đổi. Test từng lỗi chạy riêng đã đạt 1 passed trong 23,67 giây, rồi toàn suite đạt kết quả trên.
- `python -m pytest -q tests/test_web.py`: **33 passed**, không gọi API thật.
- Bốn test bắt buộc có trong `tests/test_web.py`: session/SSE tới final, state không chứa api_key, compact tắt trả 400, hai request chat đồng thời trả 409.
- Trở ngại môi trường ban đầu đã được giải quyết: người dùng cấp key và yêu cầu tạo `.env` được ignore; Docker Desktop Linux đã chạy, image đã build. Không in key vào tài liệu/log.
- UI core/A/B1/B2 với Gemini thật `gemini-3.1-flash-lite` prompt mode đã chạy, có [summary](demo_output/ui-live-2026-10-27/summary.json), ảnh và raw events trong [nghiệm thu live](ui-live-acceptance.md). Memory đạt 16 kiểm tra cấu trúc/5 lượt; B1 recall không đọc log lại; sáu thử nghiệm sandbox thực tế đã chạy.
- B2 đo đúng/sai riêng biệt: Code Mode payments=152 đúng, prompt 1808; native payments=14 sai, prompt 423832. Summary passed nói về tích hợp UI, không biến native sai thành đạt chất lượng.
- Hai endpoint local `127.0.0.1:11434/api/tags` và `127.0.0.1:1234/v1/models` đều trả URLError lúc kiểm tra, chưa có provider local dùng cho demo.
- Chrome headless đạt **33 kiểm tra fixture**, không page errors: Memory 17; core/context/stream/cancelled 13; light/dark/mobile 3. `text_delta` không nhân đôi bubble, biểu đồ 600 → 800 → 200, checkpoint, cảnh báo ngưỡng 80%, cancelled notice/reset đều đạt. [Ảnh](ui-verification-2026-10-27.png) và [JSON](demo_output/ui-verification-2026-10-27.json) có nhãn **FIXTURE ONLY**, không phải model thật.
- B1 **OFFLINE / FakeClient** chạy compaction và baseline trên dữ liệu tạm, không tác động kho làm việc. [Compaction](demo_output/b1-offline-verification/compaction.json): 775 → 372 token ước lượng, history hợp lệ. [Baseline](demo_output/b1-offline-verification/baseline.json): 141.194 → 200 rồi 352 → 211, history hợp lệ. Không kết luận chất lượng model từ đáp án soạn sẵn.
- Đối chứng B1 **Gemini thật** đã có [summary](demo_output/b1-live-comparison-2026-10-27/summary.json): compaction nhớ TTL/retry, baseline nhớ retry và bỏ TTL ở bước 5; baseline bước 6 lỗi 429 nên không hoàn thành. Tool try_fix là mô phỏng demo, không sửa source thật. Chi tiết token/checkpoint trong [nghiệm thu live](ui-live-acceptance.md).
- Uvicorn đã khởi động ở localhost port 8767 để kiểm thử browser và server đã dừng sau kiểm tra. Các sửa che log/exception và bảo vệ vòng đời session đều nằm trong bộ pytest đã pass. Dự án không có `plans/` hoặc phase files; bảng tiêu chí dưới đây dùng để đồng bộ tiến độ.
- Smoke test Uvicorn mới nhất ở port 8768 sau sửa logging: root, tạo core session, state và static đều PASS; access log sau tạo session không có Logging error hoặc credential. Không gọi model trong smoke test; server đã dừng.

## Tám tiêu chí nghiệm thu mục 6

| # | Tiêu chí | Trạng thái và bằng chứng |
|---|---|---|
| 1 | Uvicorn chạy; core chat/tool stream | Đạt: Uvicorn, FakeClient và core/model thật qua UI, có core.json/core.png trong evidence live. |
| 2 | Bật/tắt plugin; plugin thiếu báo lỗi rõ, server sống | Test tham số hóa cả bốn feature, lỗi tạo plugin trả 400, sau lỗi vẫn tạo core session được. |
| 3 | Token/chart cập nhật mỗi llm_response; compact làm sụt | Đạt hiển thị: fixture 800 → 200; live auto 6259 → 4464 rồi 4768 → 2672. Manual 4594 → 4617 tăng nhẹ và được giữ nguyên. Số history sau compact là estimated, không hứa mọi compact đều giảm. |
| 4 | Memory/Context hiển thị đúng event | Đạt: API/browser tests cùng ảnh Memory/Context thật ngày 27/10. |
| 5 | API key không trong response/log/file | Đạt trong phạm vi Web: SecretStr/redaction/validation/transcript/log có test; scan text web/reports/tests không thấy key thật, `.env` được ignore. Key chỉ lưu `.env` theo yêu cầu mới của người dùng. |
| 6 | Đủ 5 bước UI với model thật và ảnh báo cáo | Đạt luồng UI: core/A/B1/B2 model thật và Docker thật, ảnh đã đưa vào báo cáo. Native B2 sai số đếm được ghi riêng, không tính như kết quả chất lượng đạt. |
| 7 | test_web pass, không API | Đạt: Web 33 passed; toàn suite sau sửa test được chấp thuận đạt 120 passed, 1 skipped, exit 0. |
| 8 | README/báo cáo hoàn chỉnh | Đã có hướng dẫn, 7 mục báo cáo, ảnh/số liệu thật và giới hạn. Không khẳng định hoàn thành đúng giờ hạn nộp từ dữ liệu kiểm tra này. |

## Cách mở và thử

Từ thư mục `baitap/bt-tuan7`:

```powershell
python -m pip install -r requirements.txt
python -m uvicorn web.app:app --host 127.0.0.1 --port 8000
```

Mở `http://127.0.0.1:8000` (API docs ở `/docs`). Nhập URL/key/model hoặc cấu hình `LLM_*` theo README. Tạo session không bật plugin, yêu cầu dùng tool, quan sát Tool calls và token. Kết thúc session trước khi tạo session mới. Bật Memory cho bước 1–3; bật Compaction với context limit thấp cho bước 4; chuẩn bị log bằng generator và Docker cho bước 5, rồi so Code mode với Native log tools ở hai session riêng. Chi tiết lệnh có trong [README](../README.md).

Server demo được mở riêng tại **http://127.0.0.1:8771** từ thư mục dự án: chọn **Prompt**, để trống URL/key/model để dùng `.env`. Tiến trình có sẵn trên cổng 8000 không bị thay đổi.

Không dùng các mẫu phản hồi offline làm bằng chứng model thật. Giữ nguyên ảnh và raw events A hiện có; ghi mọi lần chạy lại sang thư mục khác trong `reports/demo_output/`.

## Ghi chú quyết định và phần còn lại

Session Web trong RAM, không lưu transcript core để tránh ghi credential; plugin memory vẫn lưu dữ liệu nghiệp vụ theo thiết kế. Nội dung model/tool/checkpoint hiển thị bằng text. Bộ lọc log che exception có thể chứa key nhưng giữ cấu trúc bản ghi Uvicorn để không làm hỏng formatter. Lỗi hook giữa lượt đóng session nhằm ngăn dùng lại history có cặp tool call/result chưa hoàn chỉnh. `text_delta` cập nhật bubble hiện tại, phản hồi hoàn tất thay nội dung thay vì thêm bubble trùng. Các thay đổi được kiểm chứng bằng pytest và browser fixture nêu trên.

Code Mode và Native log tools không bật cùng lúc để giữ đối chứng dễ đọc. Chưa bổ sung đăng nhập hoặc cơ chế lưu session lâu dài vì ngoài phạm vi. Ghi chú này đồng thời làm nhật ký quyết định cho lần hoàn thiện UI, không tạo thêm tài liệu ngoài phạm vi task.

Giới hạn còn lại: baseline B1 bước 6 lỗi rate limit 429; provider local chưa kiểm tra; test symlink cần quyền tạo symlink trên Windows để chạy. Kết quả B2 mới chỉ một câu, không thay bảng benchmark bốn câu đã bàn giao. Gói ZIP A ngày 22/10 là bằng chứng lịch sử, không phải gói đóng toàn bài mới.
