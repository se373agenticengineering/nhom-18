# Kế hoạch: Markdown an toàn và hội thoại không bị khóa bởi bản nháp

## Mục tiêu

- Hiển thị Markdown cơ bản trong câu trả lời trợ lý đúng định dạng, không để lộ dấu `**`, `-` hay `1.`.
- Bản nháp đang mở không chặn câu hỏi độc lập hoặc tra cứu chỉ đọc; câu hỏi đi phép năm phải được định tuyến tới HR như bình thường và giữ nguyên bản nháp.
- Câu hỏi/nhắc bổ sung dùng nhãn tiếng Việt, không lộ key schema như `reason`, `date_from`, `leave_type`.
- Một phản hồi không lặp câu hỏi và không chèn lời chào giữa nội dung.
- Nút **Tạo** đóng bản nháp có kiểm tra revision nguyên tử rồi thực thi action đúng một lần; lỗi có thể phục hồi an toàn.

## Phạm vi Markdown

Renderer nằm ở `web/app.js` (`richText`) và hiện tạo đoạn văn/danh sách bằng `textContent`. Mở rộng renderer theo allowlist, không gán `innerHTML` trực tiếp:

1. Hỗ trợ đoạn văn, xuống dòng, tiêu đề, danh sách có thứ tự/không thứ tự, **đậm**, *nghiêng*, `inline code`, blockquote và liên kết HTTP(S).
2. Tách token Markdown rồi dựng DOM bằng `createElement`/`textContent`; URL phải parse và giới hạn protocol `https:`/`http:`. Link mở tab mới kèm `rel="noopener noreferrer"`.
3. Không cần hỗ trợ HTML thô, ảnh nhúng, bảng hoặc cú pháp mở rộng trong phiên bản đầu; hiển thị chúng như văn bản thường.
4. Giữ nguyên nội dung tin nhắn và xuống dòng khi render lịch sử. Không biến Markdown trong nội dung người dùng thành HTML.
5. Bổ sung CSS cho heading, code, quote và danh sách, bảo đảm đọc được trên panel hẹp và bàn phím/screen reader.

## Sửa hội thoại và gửi bản nháp

1. Phân loại riêng lượt chat khi draft mở: câu hỏi/tra cứu chỉ đọc chuyển sang router thường với draft giữ nguyên; cập nhật form ở hội thoại draft; yêu cầu ghi mới vẫn phải làm rõ với người dùng.
2. Không đưa dữ liệu draft vào ngữ cảnh classifier khi xử lý yêu cầu đọc độc lập, tránh prompt khiến agent chỉ hỏi trường còn thiếu.
3. Bảo vệ đầu ra draft bằng metadata tiếng Việt: thay key schema lọt ra bằng label, loại câu chào lặp, và chỉ tạo một câu trả lời tổng hợp (không nối hai phản hồi hỏi thiếu trùng nhau).
4. Khi gửi form, xác minh `draft_id`, action và revision trên draft active trước thao tác đóng. Thực hiện compare-and-swap; không đọc lại qua API chỉ trả draft active sau khi đã đóng thành `created`.
5. Bảo đảm lỗi action có thể mở lại draft có kiểm soát; lỗi stale revision trả bản mới nhất để người dùng thử lại. Không retry thao tác ghi có kết quả không xác định.

## Kiểm thử và nghiệm thu

- Renderer: Markdown hợp lệ, văn bản HTML/script không thực thi, URL nguy hiểm bị loại, nội dung thường giữ nguyên.
- Draft: tra cứu số ngày phép trong lúc draft nghỉ phép mở vẫn chạy đúng action đọc; draft ID/revision/inputs không đổi.
- Hội thoại: câu hỏi bổ sung tiếng Việt, không lộ key schema, không lời chào giữa câu, không lặp câu hỏi.
- Gửi form: draft active đúng revision được tạo một lần; revision cũ, draft đã hủy hoặc action không khớp bị từ chối; lỗi thực thi phục hồi draft theo quy tắc hiện có.
- Chạy bộ kiểm tra UI/API phù hợp và thử tay trên app với dữ liệu giả; xác nhận không phát sinh ghi cho câu hỏi tra cứu.

## Tiến độ

- Đã sửa kiểm tra submit để xác thực draft active trước khi đóng; bổ sung kiểm thử hồi quy.
- Đã thêm phân loại `other_request` cho câu hỏi độc lập khi draft mở; draft được giữ ngoài ngữ cảnh router thường.
- Đã thêm chuẩn hóa câu trả lời để thay key kỹ thuật bằng nhãn tiếng Việt và bỏ lời chào lặp; bỏ ghép hai câu hỏi sau cập nhật.
- Trợ lý đã hiển thị Markdown cơ bản trong phản hồi bằng các phần tử DOM, gồm chữ đậm, chữ nghiêng, danh sách đánh số, mã nội dòng, trích dẫn và liên kết HTTP(S).
