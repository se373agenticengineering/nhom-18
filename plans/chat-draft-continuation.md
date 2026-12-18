# Kế hoạch: tiếp tục điền bản nháp trong cùng đoạn chat

## Vấn đề

PR #195 thêm form xác nhận có các trường cấu trúc cho yêu cầu do trợ lý đề xuất. Khi người dùng gửi thêm thông tin trong cùng đoạn chat, lượt mới có thể tạo một `SubtaskResult` `needs_confirmation` khác. Backend hiện chỉ nối lượt mới với yêu cầu trước ở nhánh `ask_user`; draft chờ xác nhận chưa có trạng thái riêng để cập nhật. Frontend thêm một `draftCard` vào mỗi tin trả lời, nên các form cũ vẫn nằm trong lịch sử và có thể gây bấm nhầm.

## Mục tiêu

- Người dùng có thể bổ sung hoặc sửa từng trường bằng tin nhắn tiếp theo trong cùng `thread_id`.
- Agent kết hợp thông tin mới với draft đang mở, giữ các trường cũ không bị thay thế.
- Mỗi thread chỉ có tối đa một draft ghi đang hoạt động và một vị trí form trên UI.
- Draft mới nhất vẫn qua bước người dùng rà soát và bấm **Tạo**; chat không tự ghi nghiệp vụ.
- Mở lại thread khôi phục đúng draft đang hoạt động và trạng thái hoàn tất/hủy không tạo form mồ côi.

## Phạm vi và nguyên tắc

Áp dụng cho các action chat đang dùng `needs_confirmation`, ban đầu là `hr.review_leave`, `ops.create_stock_request`, `hr.create_employee` và `finance.prepare_payment`. Phần này không thay đổi luồng hỏi đáp thông thường, approval hay quyền ghi của action.

Danh tính luôn lấy từ phiên server. Không nhận `thread_id`, `draft_id`, action hoặc quyền từ nội dung do model sinh ra nếu chưa kiểm tra với trạng thái phía server. Trước khi gọi action vẫn xác thực lại allowlist, policy, CSRF và dữ liệu đầu vào như hiện tại.

## Thiết kế đề xuất

### 1. Trạng thái draft theo thread

Thêm API trong `ChatThreadStore` để đọc, tạo, cập nhật và đóng draft đang hoạt động. Mỗi thread có tối đa một active draft với các trường tối thiểu:

- `draft_id`, `thread_id`, `user_id`, `action`, `title`;
- `inputs` đã chuẩn hóa, `missing`, `revision` tăng đơn điệu;
- `status` (`collecting`, `ready`, `created`, `cancelled`, `superseded`), `updated_at`, `last_run_id`.

Lưu bằng bảng riêng hoặc trường trạng thái có migration rõ ràng; đặt ràng buộc một draft active cho mỗi `thread_id`. Đọc/ghi luôn kiểm tra chủ sở hữu thread. Không đưa bản draft vào trace/audit như một bản sao không cần thiết; tiếp tục áp dụng quy tắc redaction hiện có cho lịch sử chat. Không lưu dữ liệu form trong local storage làm nguồn sự thật.

### 2. Nhận diện lượt bổ sung và hợp nhất trường

Trong `DemoOpsAgent.run`, sau khi kiểm tra quyền sở hữu thread, nạp active draft trước khi phân loại lượt mới. Bộ điều phối phải phân biệt:

- **bổ sung/sửa draft hiện tại**: hiểu câu trả lời theo action và các trường còn thiếu của draft đó;
- **yêu cầu mới cùng action**: hỏi rõ người dùng muốn sửa draft hiện tại hay bắt đầu yêu cầu khác;
- **yêu cầu ghi action khác**: giữ draft cũ, hỏi xác nhận trước khi thay active draft;
- **hủy draft**: đánh dấu hủy và bỏ form khỏi vùng active.

Hợp nhất theo allowlist trường của action. Chỉ cập nhật giá trị mới có căn cứ trong tin nhắn/context hội thoại; giá trị rỗng không xóa trường đã có. Nếu phát hiện giá trị mâu thuẫn (ví dụ hai ngày khác nhau mà không rõ là sửa ngày), hỏi một câu làm rõ và giữ draft hiện tại. Sau hợp nhất, tính lại `missing` bằng validator/action schema, không tin danh sách thiếu do LLM tự khai.

Giữ nguyên `draft_id`, tăng `revision`, cập nhật active draft phía server, rồi trả draft đã hợp nhất trong kết quả lượt mới. Kết quả ghi thành công đóng active draft; lỗi ghi giữ draft để người dùng thử lại có kiểm soát. Draft cũ bị thay chỉ chuyển `superseded` sau khi người dùng xác nhận bắt đầu draft mới.

### 3. Một vùng form duy nhất trên giao diện

Trong `web/app.js`, thay cách gắn `draftCard` độc lập vào từng tin nhắn bằng một `activeDraftSlot` duy nhất cho thread. Mỗi bản trả lời có draft gọi hàm upsert theo `draft_id`/`revision`:

- cùng `draft_id`: cập nhật dữ liệu và nhãn trong card hiện có;
- revision mới hơn: thay nội dung card tại đúng slot, không append card thứ hai;
- draft bị hủy/đã tạo/thay thế: xóa card active và hiển thị một dòng trạng thái gọn trong lịch sử;
- draft khác action khi còn draft active: UI chờ quyết định của người dùng, không tự thay form.

Đặt slot ở vị trí ổn định gần vùng soạn tin để form mới nhất không trôi giữa lịch sử dài. Tin nhắn cũ giữ nguyên, nhưng không render lại các draft đã lưu trong `turn.meta` khi mở lịch sử. API lấy thread trả active draft riêng; UI nạp đúng một lần sau khi render lịch sử.

### 4. Submit an toàn và chống dữ liệu cũ

Gửi kèm `draft_id` và `revision` khi người dùng bấm **Tạo**. Server từ chối nếu draft đã đóng hoặc revision không còn mới nhất; UI tải lại bản mới nhất thay vì submit dữ liệu cũ. Chỉ server lấy action/owner từ active draft và kiểm tra quyền lại; client không thể đổi action bằng payload. Chặn submit lặp khi request đang chạy và trả trạng thái kết quả rõ ràng.

## Các bước triển khai

1. **Contract và store:** định nghĩa `ActiveDraft`, trạng thái, merge policy theo action; thêm migration/store API và kiểm tra ownership.
2. **Backend tiếp tục draft:** nạp active draft theo thread, phân loại lượt bổ sung/sửa/hủy/yêu cầu mới, merge/validate và trả revision cập nhật. Xử lý cạnh tranh hai lượt cùng thread.
3. **API khôi phục thread:** đưa active draft vào `GET /api/assistant/threads/{thread_id}`; bảo đảm lịch sử không phát lại form cũ.
4. **UI một slot:** upsert card hiện tại, hydrate khi mở thread, xử lý cancel/created/superseded và phản hồi revision cũ.
5. **Kiểm thử theo tầng:** unit merge/state, API owner/CSRF/revision, UI một card, rồi kiểm thử tay live LLM bằng dữ liệu hư cấu.

## Tiêu chí nghiệm thu

- Một yêu cầu nghỉ phép thiếu trường tạo đúng một draft.
- Tin nhắn sau bổ sung ngày/loại phép/buổi nghỉ cập nhật đúng các trường đó, giữ các trường trước và giữ nguyên `draft_id`.
- Sau nhiều lượt bổ sung, DOM của thread có đúng một `.ws-draft` active và card nằm cùng vị trí.
- Mở lại thread vẫn hiện duy nhất draft mới nhất; các draft lịch sử không xuất hiện lại.
- Mâu thuẫn giữa thông tin mới và cũ dẫn tới hỏi làm rõ, không âm thầm ghi đè.
- Yêu cầu action mới không làm mất draft cũ trước khi người dùng xác nhận.
- Draft đã tạo/hủy không còn nút **Tạo**; submit bằng revision cũ không tạo thêm phiếu.
- Thread khác hoặc user khác không đọc/sửa được draft; chính sách và kiểm tra quyền action vẫn được thực thi khi submit.
- Test không gọi LLM thật; live LLM chỉ dùng cho kiểm thử thủ công riêng.

## Rủi ro cần xử lý

- Model có thể nhầm thông tin bổ sung với yêu cầu mới; ưu tiên `active_draft` và field còn thiếu, hỏi rõ khi phân loại không chắc.
- Hai tab cùng sửa một draft có thể ghi đè; dùng `revision` compare-and-swap.
- Lưu lý do nghỉ phép làm tăng bản lưu dữ liệu nhạy cảm; giới hạn trường, áp dụng redaction, thời hạn lưu hiện có và không đưa nội dung lý do vào audit/trace.
- Chỉ ẩn card cũ bằng CSS không giải quyết duplicate submit; trạng thái active và revision phải được kiểm ở server.

## Trạng thái triển khai issue #196

- Đã bắt đầu thread ngay từ tin nhắn đầu tiên để draft được lưu vào thread bền vững trước khi người dùng mở lại lịch sử.
- Đã lưu active draft trên `chat_threads` với migration SQLite/PostgreSQL, ownership theo user/thread và revision compare-and-swap.
- `DemoOpsAgent` đưa draft hiện hành vào context khi tiếp tục chat, ưu tiên ngữ cảnh draft khi lượt trước là `ask_user`, hợp nhất giá trị người dùng vừa cung cấp, giữ `draft_id`, tính lại trường thiếu; mỗi thread chỉ nhận một candidate form.
- Khi có active draft, model chỉ nhận trạng thái form hiện tại và tin nhắn mới nhất làm ngữ cảnh phân loại; không nhận transcript/summary cũ để suy luận lại form. Merge chỉ áp dụng các khóa action thực sự trả về trong subtask. Với đơn nghỉ phép, chỉ có trường `reason` được biên tập trang trọng; các thông tin bổ sung khác vào trường cấu trúc như `date_from`, `leave_type`, `session`.
- Form nằm trong một slot cố định gần ô soạn tin, được nạp khi mở thread và có thao tác hủy. Lịch sử lượt cũ không render lại draft card.
- Submit kiểm tra draft hiện hành theo owner, action, ID và revision; đóng trạng thái trước khi chạy action để hai submit đồng thời không tạo hai phiếu. Lỗi action mở lại draft nếu revision vẫn là revision đặt chỗ.
- Khi đang có draft mà model trả candidate cho action khác, backend giữ form hiện hành và yêu cầu người dùng hoàn tất/hủy trước. Hành vi xác nhận thay draft cũ chưa được tự động triển khai.
- Đơn nghỉ phép dùng duy nhất trường `reason`; agent biên tập ý người dùng thành lý do tiếng Việt trang trọng. Không hiển thị riêng nội dung chat gốc trong form.
- Với draft cũ còn khóa `message`, API đọc chuyển sang `reason` để giao diện chỉ còn một trường lý do.
- Các trường bắt buộc mới của form (`branch`, `reason`, `joined_date`, các trường ngày/loại/buổi nghỉ) được kiểm ở cả draft và action registry; không tự lấp branch/role/ngày khi chưa có dữ liệu.
- Đã chạy kiểm thử tự động chọn lọc cho draft/API/router và kiểm tra tay với agent thật bằng dữ liệu hư cấu; chưa bấm Tạo.

## Kế hoạch chi tiết: hỏi đáp và thu thập thông tin cho draft

### Mục tiêu

- Agent trả lời được câu hỏi tự nhiên về trường của form, kể cả khi draft đang mở; câu hỏi giải thích không làm thay đổi draft hoặc revision.
- Agent chỉ điền giá trị người dùng đã nêu rõ. Không tự suy ra lý do nghỉ, loại phép, ngày hay buổi nghỉ từ một lời xin nghỉ chung chung.
- Khi đã hiểu loại yêu cầu nhưng còn thiếu dữ liệu, agent mở/giữ một draft từng phần, hỏi các thông tin cần thiết bằng tiếng Việt rồi cập nhật cùng draft qua các lượt chat.
- Agent tự chọn hỏi gộp hay hỏi từng trường theo ngữ cảnh; người dùng có thể hỏi ý nghĩa hoặc lựa chọn của bất kỳ trường nào.
- Chỉ khi đủ trường bắt buộc, form mới báo sẵn sàng để người dùng kiểm tra và bấm Tạo. Không có thao tác ghi tự động từ chat.

### 1. Metadata ngữ nghĩa cho trường form

Mở rộng contract action để mỗi trường có metadata thống nhất với UI:

- `key`: khóa kỹ thuật nội bộ, ví dụ `leave_type`;
- `label_vi`: nhãn hiển thị, ví dụ “Loại phép”;
- `help_vi`: giải thích ngắn cho người dùng;
- `choices`: các mã hợp lệ cùng nhãn tiếng Việt, ví dụ `annual` → “Phép năm”, `unpaid` → “Nghỉ không lương”;
- `required`, `ask_vi` và quy tắc có được suy ra hay phải do người dùng cung cấp.

Khai báo theo action trong `agents/hr/agent.yaml` để catalog, agent, API và form dùng cùng nguồn. Ví dụ đơn nghỉ: “Lý do” cần nêu lý do thực tế; “Ngày bắt đầu” và “Ngày kết thúc” xác định khoảng nghỉ; “Loại phép” có hai lựa chọn nêu trên; “Buổi nghỉ” gồm cả ngày, buổi sáng, buổi chiều. Chỉ đưa nhãn/giải thích/lựa chọn cần thiết cho model và renderer; không để model tự dịch khóa nội bộ thành nhãn.

### 2. Điều phối một lượt chat khi có draft

Thêm một bước xử lý hội thoại draft trước router nghiệp vụ thường. Đầu vào là tin nhắn mới nhất, trạng thái draft chuẩn phía server và metadata trường. Đầu ra có cấu trúc riêng, không phải `OpsRequest` và không có quyền gọi action ghi:

- `explain`: trả lời ý nghĩa/lựa chọn của trường; không merge, không tăng revision;
- `update`: chỉ trả các trường được người dùng cung cấp hoặc sửa trong lượt mới;
- `clarify`: hỏi lại khi không rõ trường nào hoặc giá trị nào được muốn thay đổi;
- `cancel`: đóng draft theo luồng hủy hiện có;
- `new_request`: giữ draft cũ và hỏi người dùng hoàn tất/hủy trước khi bắt đầu yêu cầu ghi khác.

Cho phép một lượt vừa hỏi về trường vừa cung cấp giá trị khác: trả lời câu hỏi, cập nhật riêng các giá trị có bằng chứng, giữ nguyên mọi trường còn lại. Nếu người dùng chỉ nói “Trường gì?” mà không chỉ trường nào, agent giải thích các trường còn thiếu hoặc hỏi họ muốn biết trường nào; không trả câu chặn chung.

Khi không có draft, câu hỏi hội thoại thông thường tiếp tục qua nhánh chat/SOP hiện có. Khi yêu cầu nghiệp vụ rõ nhưng thiếu dữ liệu, tạo draft từng phần để cùng thread có trạng thái bền vững và một form duy nhất; không đợi model bịa đủ dữ liệu mới tạo form.

### 3. Quy tắc bằng chứng và hỏi thông tin thiếu

- Bỏ chỉ dẫn hiện tại yêu cầu model tự tạo câu `reason` từ ý định chung. `reason` ban đầu để trống nếu người dùng chưa nêu lý do.
- Mỗi giá trị update cần kèm bằng chứng trích từ tin nhắn người dùng hiện tại. Backend chỉ nhận trường trong allowlist và kiểm tra bằng chứng trước khi merge; với `reason`, không có bằng chứng nêu lý do thì tuyệt đối không ghi giá trị.
- Cho phép biên tập lý do thành câu trang trọng chỉ sau khi đã có ý lý do được người dùng cung cấp. Câu trang trọng phải giữ nguyên nghĩa, không tự thêm tình tiết như “việc cá nhân”.
- Dùng validator server làm nguồn sự thật cho `missing`; với đơn nghỉ phép, lý do là trường bắt buộc như ngày, loại phép và buổi nghỉ. Không tin `missing` do model khai.
- Agent tự chọn gộp các trường còn thiếu khi yêu cầu rõ và dễ trả lời, hoặc hỏi từng trường khi cần giải thích/làm rõ. Câu hỏi luôn dùng `ask_vi`/`label_vi`; không in `date_from`, `leave_type`, tên enum hay khóa schema ra chat.
- Sau khi user trả lời một phần, cập nhật đúng trường có bằng chứng, hỏi phần còn thiếu tiếp theo theo lựa chọn hội thoại của agent, giữ `draft_id` và không tạo form thứ hai.

### 4. Giao diện và phản hồi

- Giữ một `activeDraftSlot` như hiện tại; cả phản hồi `explain`, câu hỏi thu thập và cập nhật form đều tham chiếu cùng draft.
- Draft chưa đủ dữ liệu có nhãn “Còn thiếu thông tin”; khi đủ mới hiện trạng thái sẵn sàng. Nút Tạo vẫn qua bước xác nhận hiện tại.
- Render lỗi/thiếu dữ liệu bằng nhãn tiếng Việt từ metadata. Trường lựa chọn có phần giải thích hoặc lựa chọn hợp lệ khi người dùng hỏi; không bắt buộc thêm hướng dẫn dài thường trực nếu UI chật.
- Câu trả lời giải thích không làm biến mất form, đổi nội dung, tăng revision hoặc ghi lịch sử như một bản draft mới.

### 5. Các bước triển khai

1. **Chốt contract metadata:** bổ sung schema/catalog cho nhãn, giải thích, lựa chọn, trường bắt buộc, `ask_vi` và chính sách suy luận; khai báo cho `hr.review_leave`, kiểm tra catalog load và validate.
2. **Tạo bộ điều phối draft:** phân loại `explain/update/clarify/cancel/new_request`, đưa metadata tiếng Việt vào ngữ cảnh, trả lời tự nhiên tiếng Việt và không gọi dispatcher khi chỉ giải thích.
3. **Sửa thu thập đơn nghỉ phép:** mở draft từng phần khi ý định đủ rõ; bỏ mọi default không có căn cứ; thêm `reason` vào validator thiếu; yêu cầu evidence cho update và giữ nguyên form khi thiếu.
4. **Nối UI:** biểu diễn trạng thái thiếu/đủ từ server, dùng metadata chung cho label/options/help, giữ một slot khi chat hỏi đáp hoặc bổ sung nhiều lượt.
5. **Mở rộng theo action:** sau khi HR ổn định, thêm metadata và câu hỏi thu thập cho stock request, tạo nhân viên và đề nghị thanh toán; không thay đổi allowlist/policy/action authorization.
6. **Kiểm thử và chạy thử agent thật:** unit cho metadata, evidence, required fields, revision và draft không đổi khi help; API cho ownership/CSRF; UI một slot; live LLM với dữ liệu hư cấu trước khi hoàn tất.

### Tiêu chí nghiệm thu

- Với “Ê cho tôi xin nghỉ được không?”, agent không điền lý do/loại phép/ngày/buổi nghỉ nếu chưa được nói; nó hỏi các thông tin còn thiếu bằng tiếng Việt và giữ draft từng phần.
- Với “Trường gì?” hoặc “Loại phép là gì?”, agent giải thích tự nhiên bằng nhãn/lựa chọn tiếng Việt, không lộ khóa kỹ thuật; draft và revision không đổi.
- Với câu trả lời chỉ có ngày, chỉ ngày được cập nhật; lý do vẫn trống và tiếp tục được hỏi cho tới khi người dùng nêu lý do.
- Khi người dùng cung cấp lý do thân mật, form có một câu lý do lịch sự giữ đúng ý, không thêm sự kiện; form vẫn chỉ có một trường lý do.
- Agent có thể hỏi gộp hoặc từng trường theo ngữ cảnh, nhưng luôn bao quát mọi trường bắt buộc còn thiếu và không tự lấp trường im lặng.
- Nhiều lượt hỏi, giải thích và bổ sung chỉ cập nhật một `draft_id`, một slot form; câu hỏi giải thích không sinh candidate ghi hoặc tăng revision.
- Khi đủ thông tin, người dùng vẫn phải kiểm tra form và bấm Tạo; không có thao tác nghiệp vụ nào xảy ra chỉ do trả lời trong chat.

### Tiến độ triển khai

- Đã thêm metadata nhãn, giải thích, lựa chọn và câu hỏi tiếng Việt vào catalog cho đơn nghỉ phép, tạo nhân viên, đề nghị chuyển hàng và đề nghị thanh toán.
- Đã thêm lượt hội thoại riêng cho draft đang mở (`explain`, `update`, `update_and_explain`, `collect`, `clarify`, `new_request`); câu hỏi trường không gọi router/action và giữ nguyên revision.
- Đã yêu cầu bằng chứng trích từ tin nhắn mới cho từng giá trị cập nhật; lý do nghỉ là bắt buộc và không được sinh nếu người dùng chưa nêu lý do.
- Đã chạy 47 test API/router chọn lọc. Chạy thử agent thật với dữ liệu hư cấu: yêu cầu thiếu trường mở draft một phần và hỏi lý do; “Trường gì?” giải thích đủ các mục bằng tiếng Việt mà không đổi revision; ngày/loại phép/buổi nghỉ/lý do có bằng chứng được cập nhật cùng draft. Không bấm Tạo.
