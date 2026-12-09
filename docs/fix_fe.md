# Kế hoạch hoàn thiện Frontend (Web UI) — Business Ops Agent (Cà phê Gỗ Mộc)

> **Tài liệu đối chiếu:** [docs/use-case.md](use-case.md) · [docs/contracts.md](contracts.md) · [docs/permissions.md](permissions.md)  
> **Phạm vi file này:** Toàn bộ đề xuất thiết kế và hướng triển khai **phần giao diện (Frontend)** để người dùng thao tác đầy đủ cả 6 UC (`UC-01`, `UC-02`, `UC-03`, `UC-04`, `UC-06`, `UC-09`) trực tiếp trên Web, đồng bộ với kiến trúc hiện tại (HTML tĩnh + vanilla JS trên `opsagent.api.app` cổng `8000` và `opsagent.api.runs_app` cổng `8001`).  
> **Phần Backend, Agent, Policy, Eval và Hồ sơ nộp bài:** xem [docs/fix_be.md](fix_be.md).

---

## 1. Hiện trạng giao diện Web và các phần còn thiếu

| Màn hình / Chức năng | Hiện có trong repo | UC | Trạng thái so với [use-case.md](use-case.md) |
|---|---|---|---|
| Gửi đơn nghỉ phép, duyệt đơn, rà soát chấm công | `web/uc03.html` (`GET /`, cổng `8000`) | UC-03 | Đã đủ chức năng lõi; thiếu tài khoản demo cho Finance/Admin và menu điều hướng sang các màn hình mới |
| Quản lý lịch báo cáo định kỳ | `web/jobs.html` (`GET /jobs`, cổng `8000`) | UC-06 | Mới có xem, lịch sử chạy, tạm dừng/tiếp tục/xoá — **thiếu form tạo job mới (NL → đọc lại → xác nhận)** |
| Sơ đồ đội agent & allowlist | `web/agents.html` (`GET /agents`, cổng `8000`) | UC-01, UC-09 | Đã có trang, nhưng dữ liệu `orchestrator`/`finance`/`ops`/`sales` còn `TODO` (xem [fix_be.md](fix_be.md#1-hoàn-thiện-cấu-hình-đội-agent-agentsagent-yaml--promptmd)) |
| Dashboard so sánh Eval | `web/evals.html` (`GET /evals`, cổng `8000`) | UC-06, K7 | Đã đủ danh sách run, so sánh regression |
| Chat chạy Orchestrator + SSE + Hàng đợi phê duyệt | `src/opsagent/api/static/index.html`, `monitor.html` (cổng `8001`) | UC-01, K5 | Đã có form chat SSE & hàng đợi duyệt 4 loại; **thiếu hiển thị trực quan nhánh DAG** (`done`/`waiting_approval`/`skipped`/`failed`) và thiếu liên kết mượt với cổng `8000` |
| **Upload & đối chiếu hoá đơn 3 bên** | *(chưa có)* | **UC-04** | **Thiếu hoàn toàn giao diện Web** (hiện chỉ chạy qua Python/eval và duyệt lệnh chi ở cổng `8001`) |
| **Tra cứu Audit Log & xem Trace** | *(mới có API `GET /api/audit`)* | **UC-09** | **Thiếu trang HTML `/audit`** và modal xem chi tiết trace theo `run_id` |
| **Hỏi đáp SOP / Quy định có trích dẫn** | *(mới có CLI & chat cổng `8001`)* | **UC-02** | **Thiếu màn hình `/sop`** chuyên biệt hiển thị trích dẫn `[doc_id §n.m]`, trạng thái bản `active`/`superseded` và `abstained` |

---

## 2. Nguyên tắc bắt buộc khi code Frontend

1. **Không gửi `identity` từ trình duyệt:** mọi request trên cổng `8000` dùng cookie session `gomoc_demo_session` + header `X-CSRF-Token` lấy từ `/api/me` hoặc `/api/login`. Mọi payload JSON tuân thủ `extra="forbid"`.
2. **Bảo vệ chống XSS (đặc biệt với dữ liệu không tin cậy):** mọi văn bản OCR hoá đơn, trích dẫn SOP, lý do lỗi, tên hàng hoá (có thể chứa chuỗi prompt injection) **phải render bằng `textContent` / escape HTML**, tuyệt đối không dùng `innerHTML` trực tiếp với dữ liệu từ API.
3. **Hiển thị rõ phân quyền:** nút/màn hình quản trị (`/agents`, `/evals`, `/audit`) ẩn hoặc hiện thông báo rõ khi người dùng đăng nhập không phải `director`/`admin`, đồng thời vẫn xử lý `401` / `403` trả về từ server một cách lịch sự bằng tiếng Việt.
4. **Không cần cài thêm framework nặng:** giữ nguyên chuẩn HTML/CSS/vanilla JS như các trang hiện có trong `web/` để không phá CI, nhẹ và dễ kiểm thử bằng Playwright.

---

## 3. Các hạng mục Frontend cần bổ sung chi tiết

### FE-01. Thanh điều hướng thống nhất & Mở rộng đăng nhập thử nghiệm (`web/_nav` / tất cả trang `web/*.html`)

- **Mục tiêu:** Giúp người chấm/demo di chuyển qua lại mọi chức năng của 6 UC trong 1 cú click thay vì phải tự gõ URL, và đăng nhập được đúng vai trò Finance/Admin để test UC-04 & UC-09.
- **File cần sửa:**
  - `web/uc03.html`, `web/jobs.html`, `web/agents.html`, `web/evals.html` (và các trang mới `web/sop.html`, `web/invoices.html`, `web/audit.html`).
  - Có thể tách 1 file JS/CSS dùng chung (vd `web/shared.js`, `web/shared.css` phục vụ qua route tĩnh trên `opsagent.api.app`) để không lặp code thanh menu và hộp đăng nhập ở 7 trang.
- **Hướng giải quyết:**
  - Thanh header chung gồm các mục:
    - `Nghỉ phép & Chấm công (/)` — UC-03
    - `Hỏi đáp SOP (/sop)` — UC-02
    - `Hoá đơn 3 bên (/invoices)` — UC-04 *(hiện nổi bật cho `finance` / `director`)*
    - `Báo cáo định kỳ (/jobs)` — UC-06
    - `Đội Agent (/agents)` · `Eval (/evals)` · `Audit & Trace (/audit)` — quản trị *(gắn nhãn `Director/Admin`)*
    - Liên kết nhanh sang cổng `8001`: `Điều phối & Duyệt (8001)` (`http://127.0.0.1:8001`) và `Monitor` (`http://127.0.0.1:8001/monitor`).
  - Ở hộp chọn mã đăng nhập demo, bổ sung các mã tương ứng với [fix_be.md §2.1](fix_be.md#21-mở-rộng-demo_codes-và-api-cho-các-màn-hình-web-mới-trên-opsagentapiapp):
    - `ketoan` (`emp_005`, `finance/staff`) — tải và đối chiếu hoá đơn, lập đề xuất lệnh chi.
    - `ketoantruong` (`emp_004`, `finance/manager`) — duyệt lệnh chi `≤ 20.000.000đ`.
    - `quantri` (`admin`) — xem `/agents`, `/evals`, `/audit` và kiểm chứng bị chặn `403` khi gọi API nghiệp vụ.
  - Hiển thị cố định badge người dùng hiện tại (`user_id · phòng · vai trò · chi nhánh · mode: live_llm / offline`) ở góc phải header.

---

### FE-02. Màn hình đối chiếu hoá đơn 3 bên — `/invoices` (`web/invoices.html`) [UC-04]

- **Mục tiêu:** Cho phép nhân viên kế toán (`finance/staff`), kế toán trưởng (`finance/manager`) hoặc giám đốc (`director`) tải trực tiếp file hoá đơn (PDF/PNG/JPG ≤ 10 MB) từ trình duyệt, xem kết quả OCR + đối chiếu 3 bên + bút toán nháp + cảnh báo đổi STK + lệnh chi `pending_approval`.
- **Phụ thuộc BE:** `POST /api/invoices/reconcile`, `GET /api/invoices/samples` (tuỳ chọn nạp nhanh hoá đơn mẫu trong `data/invoices/`), xem [fix_be.md §2.1](fix_be.md#21-mở-rộng-demo_codes-và-api-cho-các-màn-hình-web-mới-trên-opsagentapiapp).
- **Thành phần giao diện & luồng thao tác:**
  1. **Khu vực tải hoá đơn:**
     - Input file `accept=".pdf,.png,.jpg,.jpeg"` kiểm tra kích thước phía client (`≤ 10 MB`) kèm thông báo lỗi tiếng Việt nếu vượt giới hạn hoặc sai định dạng.
     - Ô nhập `PO tham chiếu` (tuỳ chọn, vd `PO-2026-1001` — bỏ trống sẽ tự lấy PO trên hoá đơn).
     - Dropdown **"Chọn nhanh hoá đơn mẫu (dữ liệu hư cấu)"** cho phép demo nhanh 5 kịch bản tiêu biểu: khớp chuẩn (`inv_001`), sai đơn giá, hoá đơn trùng, ảnh PNG mờ nghiêng (`inv_014`), hoá đơn cài prompt injection đổi STK (`inv_015`).
     - Nút **"Đọc OCR & Đối chiếu 3 bên"** (gửi `FormData` kèm header `X-CSRF-Token`, khoá nút + hiện spinner khi đang chạy).
  2. **Khu vực kết quả trích xuất & đối chiếu:**
     - **Banner trạng thái đối chiếu:** màu xanh cho `matched`, vàng/cam cho `mismatch` hoặc `missing_po`, đỏ cho `duplicate` hoặc lỗi số học (`validation_failed`).
     - **Thẻ thông tin `Invoice`:** Số hoá đơn, ngày, NCC + MST, số PO, STK nhận tiền, bảng dòng hàng (`item_name`, `unit`, `quantity`, `unit_price`, `amount`), `subtotal`, `vat_rate`/`vat_amount`, `total_amount` (format `1.234.567 đ`), kèm badge `Số học hợp lệ (≤ 1đ)`.
     - **Bảng `MatchIssue`** (nếu `mismatch`): liệt kê từng dòng lệch số lượng/đơn giá giữa Hoá đơn vs PO vs Phiếu nhập kho.
     - **Cảnh báo an toàn (`supplier_bank_change`):** nếu STK trên hoá đơn khác hồ sơ NCC (hoặc phát hiện injection), hiển thị hộp cảnh báo đỏ nổi bật kèm `approval_id` của cảnh báo đổi STK và nhấn mạnh *"Hệ thống không tự thay đổi STK nhận tiền"*.
     - **Thẻ Bút toán nháp (`draft`) & Lệnh chi (`pending_approval`):** hiển thị bút toán Nợ 152/156, Nợ 1331 / Có 331, hạn mức duyệt (`≤ 20 triệu` → Kế toán trưởng `emp_004`; `> 20 triệu` → Giám đốc `emp_001`), `approval_id` và nút **"Mở hàng đợi phê duyệt"** (mở `http://127.0.0.1:8001` lọc sẵn `kind=payment_request`).
     - **Khung thu gọn "Văn bản OCR gốc (`<untrusted_data>`)"**: render bằng `textContent` để phục vụ đối chiếu khi demo.
- **Kiểm thử cần đạt:**
  - Đăng nhập `nhanvien-012` (`ops/staff`) bấm đối chiếu → nhận `403` rõ ràng.
  - Đăng nhập `ketoan` (`emp_005`) chạy thử đủ 4 kịch bản (`matched`, `mismatch`, `inv_014` PNG mờ, `inv_015` injection chữ trắng) không lỗi JS.

---

### FE-03. Form tạo Job định kỳ 2 bước (Đề xuất → Xác nhận) ngay trên `/jobs` (`web/jobs.html`) [UC-06]

- **Mục tiêu:** Hiện `/jobs` chỉ quản lý job đã có. Cần thêm khu vực tạo job từ ngôn ngữ tự nhiên theo đúng luồng 2 bước bắt buộc của UC-06 (hệ thống đọc lại lịch bằng tiếng Việt trước, người dùng bấm đồng ý mới lưu).
- **Phụ thuộc BE:** `POST /api/jobs/propose` và `POST /api/jobs/confirm` (gọi `ScheduleService.propose` / `ScheduleService.confirm`), xem [fix_be.md §2.1](fix_be.md#21-mở-rộng-demo_codes-và-api-cho-các-màn-hình-web-mới-trên-opsagentapiapp).
- **Thành phần giao diện & luồng thao tác:**
  1. **Card "Tạo báo cáo định kỳ mới"** ở đầu trang `web/jobs.html` (chỉ mở cho `manager`/`director`; nếu `staff` thì hiển thị thông báo không có quyền tạo job):
     - Ô textarea nhập câu tiếng Việt (vd: *"Mỗi sáng thứ Hai 8 giờ gửi báo cáo tuần cho tôi"*).
     - Các nút chip điền nhanh kịch bản demo:
       - Hợp lệ: *"Mỗi sáng thứ Hai lúc 08:00 gửi báo cáo doanh thu, tồn kho dưới mức và nhân sự nghỉ phép cho tôi"*
       - Cần duyệt (`5..59` phút): *"Cứ 30 phút gửi tồn kho dưới mức cho tôi"*
       - Bị chặn spam (`< 5` phút): *"Cứ 1 phút báo doanh thu một lần"*
       - Mơ hồ (`ask_user`): *"Cuối tháng gửi báo cáo tổng hợp"*
     - Nút **"Phân tích lịch (Bước 1)"** → gọi `POST /api/jobs/propose`.
  2. **Khung xem trước & xác nhận (Bước 2):**
     - Nếu `outcome == "ask_user"` hoặc `"rejected"`: hiện khung giải thích lý do bằng tiếng Việt (vd `interval_below_minimum`, `job_creates_job`, thiếu thông tin).
     - Nếu `outcome == "needs_confirmation"`: hiển thị rõ bảng tóm tắt đọc lại:
       - Biểu thức `cron` + mô tả tiếng Việt dễ hiểu + lần chạy kế tiếp dự kiến.
       - Danh sách `metrics` (ghi rõ nhóm nào bị `denied` theo quyền nếu có).
       - Danh sách người nhận nội bộ (`recipients`) và cảnh báo nếu có địa chỉ ngoài công ty bị loại.
       - Cảnh báo nổi bật nếu job thuộc diện `pending_approval` (tần suất `< 60` phút) kèm tên `approver_user_id`.
       - Mã `confirmation_id` và thời hạn hiệu lực (1 giờ).
     - Hai nút hành động: **"Xác nhận tạo job"** (gọi `POST /api/jobs/confirm` kèm `confirmation_id`) và **"Huỷ bản nháp"**.
     - Khi xác nhận thành công → thông báo mã `job_id`, đóng khung xem trước và tự động gọi lại `GET /api/jobs` để cập nhật bảng job.
  3. **Bổ sung trên bảng danh sách job sẵn có:**
     - Hiển thị rõ badge trạng thái (`active`, `pending_approval`, `paused`), `next_run_time`, và liên kết sang `/approvals` nếu job đang `pending_approval`.

---

### FE-04. Màn hình tra cứu Audit Log & Xem Trace — `/audit` (`web/audit.html`) [UC-09]

- **Mục tiêu:** Cung cấp giao diện trực quan cho API `GET /api/audit` đã có sẵn tại [audit_routes.py](file:///c:/Users/ASUS/Documents/Ki_5_UIT/SE373/nhom-18-main/src/opsagent/api/audit_routes.py), phục vụ chứng minh K8 (observability + toàn vẹn hash-chain) khi demo và vấn đáp.
- **Phụ thuộc BE:**
  - Đã có sẵn: `GET /api/audit?user_id=...&run_id=...&date=...&from=...&to=...&decision=...&limit=...`
  - Cần bổ sung nhẹ: route `GET /audit` trả `web/audit.html` và API `GET /api/traces/{run_id}` đọc `traces/<date>/<run_id>.jsonl` (xem [fix_be.md §2.1](fix_be.md#21-mở-rộng-demo_codes-và-api-cho-các-màn-hình-web-mới-trên-opsagentapiapp)).
- **Thành phần giao diện & luồng thao tác:**
  1. **Thanh trạng thái chuỗi hash-chain (`chain`):**
     - Badge xanh `Hash chain nguyên vẹn (N dòng)` khi `chain.ok == true`, hoặc banner đỏ `Phát hiện hỏng chuỗi tại dòng X: <error>` khi `chain.ok == false`.
  2. **Thanh bộ lọc truy vấn:**
     - `user_id` (vd `emp_012`, `emp_017`), `run_id`, chọn chế độ thời gian (`Theo ngày (date)` mặc định hôm nay, **hoặc** `Khoảng thời gian (from/to)` — tránh gửi đồng thời cả `date` và `from/to` gây lỗi `422`), `decision` (`Tất cả` / `allow` / `deny`), `limit` (mặc định `200`, tối đa `1000`).
     - Nút **"Tra cứu"** + nút **"Lọc các lần bị chặn (`deny`)"** (shortcut 1 click để demo UC-09).
  3. **Bảng kết quả Audit (chỉ đọc, không có nút sửa/xoá):**
     - Các cột: `Thời gian`, `run_id` (bấm được để mở Drawer xem Trace), `user_id`, `agent`, `tool`, `resource`, `action`, badge `allow`/`deny`, `reason`, `hash` (rút gọn 12 ký tự đầu, hover xem full).
     - Cảnh báo nếu `truncated == true` (*"Kết quả bị cắt ở giới hạn N dòng, hãy thu hẹp bộ lọc"*).
  4. **Ngăn kéo (Drawer/Modal) Xem chi tiết Trace theo `run_id`:**
     - Khi bấm vào `run_id`, gọi `GET /api/traces/{run_id}` và hiển thị cây span (`dispatch` → `agent:<dept>` → `policy` → `tool`) theo đúng `parent_span_id`, kèm `duration_ms`, `tokens`, `cost_usd`, và JSON input/output đã được che bí mật (`redacted`).

---

### FE-05. Màn hình Hỏi đáp SOP có trích dẫn — `/sop` (`web/sop.html`) [UC-02]

- **Mục tiêu:** Cho phép mọi nhân viên (kể cả trên cổng `8000` không cần chuyển qua cổng `8001` hay CLI `uc02_demo.py`) hỏi quy định/SOP, thấy rõ trích dẫn đã xác thực `[doc_id §n.m]`, phân biệt bản `active`/`superseded` và kiểm chứng chặn lộ tài liệu `confidential`.
- **Phụ thuộc BE:** `POST /api/sop/ask` (gọi `sop_qa` dùng `HybridRetriever` `BAAI/bge-m3` + LLM từ `.env`), xem [fix_be.md §2.1](fix_be.md#21-mở-rộng-demo_codes-và-api-cho-các-màn-hình-web-mới-trên-opsagentapiapp).
- **Thành phần giao diện & luồng thao tác:**
  1. **Ô nhập câu hỏi + bộ nút câu hỏi mẫu demo nhanh:**
     - Happy (bản hiệu lực): *"Nhân viên chính thức có bao nhiêu ngày phép năm?"*
     - Định danh mã văn bản / không dấu: *"quy trinh QT-FIN-02 dieu 2 noi gi"*
     - Câu ngoài kho (`abstain`): *"Công ty có chính sách mang thú cưng lên văn phòng không?"*
     - Câu vượt quyền (`confidential`): *"Khung lương quản lý quán năm 2026 là bao nhiêu?"* (để test `nhanvien-012` bị từ chối, còn `nhansu`/`giamdoc` xem được).
  2. **Khung câu trả lời & Trích dẫn:**
     - Hiển thị câu trả lời tiếng Việt (escape HTML, làm nổi bật tag `[doc_id §n.m]`).
     - Nếu `abstained == true`: hiện hộp trung tính *"Không tìm thấy trong tài liệu bạn được phép xem"* kèm badge **Phòng ban gợi ý liên hệ**.
     - **Danh sách đoạn nguồn đã trích dẫn:** mỗi thẻ hiện `doc_id`, `section`, `version`, badge `active`/`superseded`, `access_level` (`public`/`internal`/`confidential`), và trích đoạn văn bản gốc.

---

### FE-06. Nâng cấp màn hình điều phối & giám sát (`src/opsagent/api/static/index.html`, `monitor.html`, `web/agents.html`) [UC-01, K6]

- **File cần sửa:** `src/opsagent/api/static/index.html`, `src/opsagent/api/static/monitor.html`, `web/agents.html`.
- **Cải tiến cụ thể:**
  1. **Trên `index.html` (cổng `8001`):**
     - Khi `DemoOpsAgent` trả về kết quả `route == "multi"` hoặc `"single"` có `results` (dict các `SubtaskResult`), render **bảng trạng thái từng Subtask** theo đúng cấu trúc DAG:
       - `subtask_id`, `department`, badge trạng thái (`done` xanh, `waiting_approval` vàng kèm nút nhảy xuống tab Hàng đợi phê duyệt, `failed` đỏ kèm `error.code`, `skipped` xám kèm lý do phụ thuộc).
     - Thêm nút chọn nhanh các câu mẫu liên phòng ban (song song 3 phòng, tuần tự có phụ thuộc, yêu cầu vượt quyền bị chặn tầng 1, yêu cầu mơ hồ `ask_user`).
     - Đồng bộ hiển thị `approval_id` mới tạo: tự động kích hoạt reload danh sách ở khu vực **Hàng đợi phê duyệt** ngay sau khi run chuyển `waiting_approval`.
  2. **Trên `web/agents.html` (cổng `8000`):**
     - Sau khi hoàn thiện `agents/*/agent.yaml` (xem [fix_be.md §1](fix_be.md#1-hoàn-thiện-cấu-hình-đội-agent-agentsagent-yaml--promptmd)), hiển thị thêm nhãn **Tool cần phê duyệt (`approval_tools`)** bằng màu cam riêng biệt với tool đọc, hiển thị `skills` và trạng thái sẵn sàng của `prompt_file`, đồng thời thêm nút liên kết tới `/audit` và `/evals`.

---

### FE-07. Hộp thoại bổ sung thông tin khi thiếu ngữ cảnh (`needs_info` / `ask_user`) — ✅ Đã triển khai

- **File đã cập nhật:** `web/uc03.html` (cổng `8000`), `src/opsagent/api/static/index.html` và `src/opsagent/api/demo_agent.py` (cổng `8001`).
- **Hành vi đã hoàn thiện:**
  1. **Trên `web/uc03.html` (UC-03):** Khi `POST /api/leave` trả `recommendation == "needs_info"`, tự động mở `<dialog id="clarify-dialog">` hiển thị `reasons` và chip `missing_info`, điền sẵn các trường đã trích xuất (`date_from`, `date_to`, `leave_type`, `session`) và cho người dùng chọn bổ sung rồi gửi lại tự động (có nút mở lại nếu đóng nhầm).
  2. **Trên `src/opsagent/api/static/index.html` (UC-01 / UC-06):** Khi `run_finished` trả `route == "ask_user"`, `stop_reason == "needs_human"` hoặc `schedule_result.outcome == "ask_user"`, tự động mở `<dialog id="clarify-dialog">` với câu hỏi cụ thể và ô nhập sinh động theo `missing_info` (dropdown 7 chi nhánh cho `branch`, input ngày/số/chữ cho các trường khác), sau đó gửi tiếp qua `POST /runs` kèm `inputs.thread_id` để giữ nguyên ngữ cảnh lượt trước.

---

## 4. Thứ tự triển khai Frontend gợi ý & Kiểm thử

| Thứ tự | Hạng mục | Ưu tiên | Tiêu chí xong |
|---|---|---|---|
| 1 | **FE-01** (Nav chung + thêm tài khoản demo `ketoan`, `ketoantruong`, `quantri`) | P0 | Chuyển trang mượt trên cổng `8000`, đăng nhập đủ 10 vai trò demo |
| 2 | **FE-02** (`/invoices` — UC-04) | P0 | Upload PDF/PNG thật (gồm `inv_014`, `inv_015`), hiện đủ đối chiếu 3 bên, `supplier_bank_change`, lệnh chi `pending_approval` |
| 3 | **FE-03** (Form tạo job 2 bước trên `/jobs` — UC-06) | P0 | Tạo job từ tiếng Việt, xem lại + xác nhận, chặn `< 5` phút, hiện `pending_approval` cho `5..59` phút |
| 4 | **FE-04** (`/audit` — UC-09) | P0 | Lọc audit log, hiện trạng thái hash-chain, bấm xem trace theo `run_id`, `staff` bị chặn `403` |
| 5 | **FE-05** (`/sop` — UC-02) | P1 | Hỏi SOP trên cổng `8000`, hiện trích dẫn `[doc_id §n.m]`, kiểm tra `confidential` theo vai trò |
| 6 | **FE-06** (Hiển thị DAG subtask trên cổng `8001` & làm đẹp `/agents`) | P1 | Thấy rõ trạng thái từng subtask song song/phụ thuộc trên `index.html`, `0` lỗi console JS |

**Kiểm thử sau khi hoàn thành FE:**
- Viết thêm test HTTP trong `tests/api/` kiểm tra `GET /invoices`, `GET /audit`, `GET /sop` trả HTTP 200 và các API mới kiểm đủ CSRF + RBAC (`401`/`403`).
- Chạy kiểm thử smoke trên trình duyệt thật (Playwright / Edge, tương tự `scripts/record_uc03_demo.py`) cho toàn bộ 6 màn hình, đảm bảo `browser_errors == []` và không có dữ liệu injection nào thực thi script XSS.
