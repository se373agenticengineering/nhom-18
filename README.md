# Business Ops Agent — Nhóm 18 (SE373)

Trợ lý vận hành đa phòng ban cho **Công ty TNHH Cà phê Gỗ Mộc** *(100% dữ liệu hư cấu)*: Orchestrator định tuyến và điều phối DAG, hỏi đáp SOP có trích dẫn (RAG), xử lý đơn nghỉ phép và chấm công (HR HITL), đối chiếu hoá đơn 3 bên (Finance), báo cáo định kỳ (Scheduler), phân quyền 2 tầng, audit log hash-chain, Web app quản trị và Telegram bot.

> Tài liệu cốt lõi: [docs/plan.md](docs/plan.md) · [docs/contracts.md](docs/contracts.md) · [AGENTS.md](AGENTS.md)  
> Nguyên tắc an toàn: **chỉ dùng dữ liệu hư cấu**, **không commit `.env`/token**, **không có tool chi tiền** (lệnh chi chỉ tạo ở trạng thái `pending_approval`).

---

## 1. Công ty hư cấu (Cà phê Gỗ Mộc)

- **Thông tin chung (`data/company/company.json`):** `Công ty TNHH Cà phê Gỗ Mộc (hư cấu)` (`gomoc_demo`, `currency: VND`, mốc dữ liệu snapshot `as_of = 2026-10-28`, email liên hệ `contact@gomoc.example`).
- **Địa bàn (7 địa điểm — `branches.json`):**
  - Trụ sở (`hq`), Kho tổng Gò Vấp (`kho_go_vap`)
  - 5 quán cà phê tại TP.HCM: Quận 1 (`q1`), Quận 3 (`q3`), Bình Thạnh (`binh_thanh`), Phú Nhuận (`phu_nhuan`), Thủ Đức (`thu_duc`)
- **Cơ cấu tổ chức (`departments.json`, `employees.json`):** **35 nhân viên** (`emp_001`–`emp_035`), **6 phòng ban** (`hr`, `finance`, `ops`, `sales`, `marketing`, `cs`), **4 vai trò chuẩn** (`staff`, `manager`, `director`, `admin`).
- **Kho dữ liệu giả lập:**
  - `data/company/`: dữ liệu chuẩn của công ty, 8 SKU nguyên liệu/bao bì (`coffee_beans_*`, `milk_*`, `paper_cup_*`…), 4 nhà cung cấp (`0000000001`–`0000000004`), đơn đặt hàng `PO-2026-1001..1003`, phiếu nhập kho, hoá đơn, khách hàng/đơn hàng CRM, lịch ca/chấm công/nghỉ phép.
  - `data/kb/`: 25 tài liệu quy chế/SOP có phân quyền (`public`, `internal`, `confidential`), phiên bản mới/cũ và tài liệu test prompt injection.
  - `data/hr/`: 18 đơn nghỉ phép mẫu, bảng công và quy chế cho luồng demo UC-03.
  - `data/invoices/`: 15 hoá đơn PDF/ảnh giả lập cho UC-04.

---

## 2. Cài đặt và khởi tạo

Yêu cầu **Python ≥ 3.11**. Chạy từ thư mục gốc của repo:

### Linux / macOS
```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"          # hoặc pip install -e ".[dev,rag]" để cài sentence-transformers cho BAAI/bge-m3 (UC-02)
cp .env.example .env             # điền LLM_API_KEY (hoặc đặt LLM_PROVIDER=fake & EMBEDDING_MODEL=hash)
python scripts/seed.py           # khởi tạo 5 SQLite DB trong var/
```

### Windows PowerShell
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"          # hoặc pip install -e ".[dev,rag]" để cài sentence-transformers cho BAAI/bge-m3 (UC-02)
Copy-Item .env.example .env      # điền LLM_API_KEY (hoặc đặt LLM_PROVIDER=fake & EMBEDDING_MODEL=hash)
python scripts/seed.py           # tạo var/hr.db, ledger.db, inventory.db, crm.db, approvals.db
python scripts/seed.py --demo    # hoặc: bộ trình diễn 8 tuần tính tới hôm nay (để trống OPSAGENT_TODAY)
```

Với **UC-02 (hỏi đáp SOP/quy định có trích dẫn)** khi dùng embedding `BAAI/bge-m3` trên máy:
```bash
pip install -e ".[dev,rag]"
python -m opsagent.rag.ingest            # nạp data/kb vào var/chroma; lần đầu tải model bge-m3
```

> Lưu ý:
> - Không cài nhóm `rag` thì đặt `EMBEDDING_MODEL=hash` trong `.env` (khi chạy eval UC-02 đặt thêm `UC02_EVAL_EMBEDDER=hash`): chạy được để kiểm logic nhưng không đo chất lượng truy xuất; khi chạy demo/eval offline đầy đủ có thể đặt `LLM_PROVIDER=fake`.
> - Eval và demo UC-02 cần LLM cấu hình trong `.env` (`LLM_API_KEY`, hoặc `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`).
> - Khi đã hoàn tất UC-03 trên `var/uc03/`, tránh trỏ `python scripts/seed.py --output var/uc03` vì seed sẽ ghi đè dữ liệu thử nghiệm của thư mục đích. `scripts/seed.py` mặc định ghi vào `var/`.

---

## 3. Chạy Web App demo & quản trị

Workspace hiện tại dùng một ứng dụng FastAPI chính (`opsagent.api.app:app`); API run độc lập ở cổng 8001 chỉ dành cho phát triển.

### 3.1. Workspace hiện tại (`opsagent.api.app:app`)
```bash
python -m uvicorn opsagent.api.app:app --app-dir src --host 127.0.0.1 --port 8000
```
Windows PowerShell (dùng virtualenv của repo):
```powershell
.\.venv\Scripts\python.exe -m uvicorn opsagent.api.app:app --app-dir src --host 127.0.0.1 --port 8000
```
Mở `http://127.0.0.1:8000`; `/` chuyển tới `/home`. Đăng nhập bằng mã demo ở mục 5.1. Các trang workspace hiện tại gồm `/transfers` (chuyển kho), `/inventory` (tồn kho), `/approvals` (phê duyệt), `/assistant` (trợ lý), cùng các màn hình `/hr`, `/jobs`, `/agents` và `/evals`. Trang `/agents` và `/evals` yêu cầu mã `giamdoc`.
- `/hr` (`web/hr.html`): Gửi đơn nghỉ phép, duyệt/từ chối theo quản lý và rà soát bất thường chấm công (xem kịch bản chi tiết trong [docs/uc03-demo.md](docs/uc03-demo.md)).
- `/jobs` (`web/jobs.html`): Xem danh sách job định kỳ, lịch sử chạy, tạm dừng / bật lại / xoá job (UC-06).
- `/agents` (`web/agents.html`): Xem sơ đồ đội agent và tool allowlist từ `agents/*/agent.yaml` *(chỉ `director`/`admin` xem được — dùng mã `giamdoc`)*.
- `/evals` (`web/evals.html`): Dashboard so sánh kết quả `evals/results/` *(chỉ `director`/`admin` xem được — dùng mã `giamdoc`)*.

### 3.2. API Run độc lập cho phát triển (`opsagent.api.runs_app:app`)
Workspace ở mục 3.1 đã mount API trợ lý và phê duyệt theo phiên đăng nhập; không cần chạy cổng `8001` để dùng giao diện mới. Chỉ khởi chạy app dưới đây khi phát triển hoặc kiểm thử trực tiếp API SSE.
```bash
# Linux / macOS
OPSAGENT_DEV=1 python -m uvicorn opsagent.api.runs_app:app --reload --app-dir src --host 127.0.0.1 --port 8001
```
```powershell
# Windows PowerShell
$env:OPSAGENT_DEV="1"
python -m uvicorn opsagent.api.runs_app:app --reload --app-dir src --host 127.0.0.1 --port 8001
```
API cần LLM để khởi động: đặt `LLM_PROVIDER` và `LLM_API_KEY` trong `.env`. Thiếu cấu hình hoặc key bị từ chối (401/403, 400/422, không có model) thì server không khởi động; lỗi tạm thời (mạng, timeout, 429, 5xx) thì vẫn chạy, trợ lý báo chưa sẵn sàng và tự thử lại mỗi 60 giây. Gửi hoá đơn bằng ô chọn tệp (mẫu trong `data/invoices/`).

Mở `http://127.0.0.1:8001` để gửi run, theo dõi event loop qua SSE và thao tác trên **Hàng đợi phê duyệt hợp nhất** (lọc theo trạng thái và 4 loại: `leave_request`, `payment_request`, `scheduled_job`, `supplier_bank_change`), hoặc mở `http://127.0.0.1:8001/monitor` để theo dõi trực tiếp run.

| Endpoint chính | Mô tả |
|---|---|
| `POST /runs` | Tạo run mới (`202 {run_id, events_url}`) |
| `GET /runs/{run_id}` | Trạng thái & kết quả run (`running` / `finished` / `failed`) |
| `GET /runs/{run_id}/events` | Stream SSE: `run_started` → `step` → `run_finished` / `run_failed` (hỗ trợ `Last-Event-ID`) |
| `GET /approvals?status=...&kind=...` | Danh sách phiếu duyệt thuộc `approver_user_id` hoặc `requested_by` |
| `POST /approvals/{approval_id}/decision` | Gửi quyết định `approved` / `rejected` kèm `note` (kiểm quyền phía server) |

---

## 4. Cách tạo và chạy Telegram Bot

Bot Telegram đóng vai trò adapter mỏng (`python-telegram-bot` v21+, long polling): mọi tin nhắn và bấm nút đều đi qua `TelegramGateway` để ánh xạ `from.id` → `Identity` từ dữ liệu nội bộ, tuyệt đối không lấy chức vụ từ tên hiển thị hay nội dung chat.

### Bước 1 — Tạo bot trên Telegram
1. Nhắn cho **`@BotFather`** trên Telegram và gõ lệnh `/newbot`.
2. Nhập tên hiển thị (ví dụ `Go Moc Ops Bot`) và username kết thúc bằng `bot` (ví dụ `gomoc_ops_demo_bot`).
3. Copy **HTTP API token** dán vào `.env` ở dòng `TELEGRAM_BOT_TOKEN=...` *(không commit `.env`)*.

### Bước 2 — Ánh xạ tài khoản Telegram thử nghiệm
1. Lấy Telegram user ID của bạn (nhắn `@userinfobot` để lấy số `Id`, ví dụ `123456789`).
2. Tạo file ánh xạ cục bộ từ file mẫu (`data/company/telegram_mapping.local.json` đã được `.gitignore` loại trừ):
   ```powershell
   Copy-Item data\company\telegram_mapping.example.json data\company\telegram_mapping.local.json
   ```
3. Mở `data/company/telegram_mapping.local.json` và thay placeholder bằng user ID thật của bạn gán tới nhân viên muốn đóng vai, ví dụ:
   ```json
   {
     "description": "Local Telegram mapping (khong commit)",
     "mappings": {
       "123456789": "emp_012"
     }
   }
   ```
   *(Để thử vai quản lý duyệt đơn, đổi `"emp_012"` thành `"emp_011"` hoặc `"emp_004"`.)*

**Tự liên kết từ Web.** Đặt `TELEGRAM_BOT_USERNAME` thành username của bot và dùng chung cơ sở dữ liệu
`DB_DIR/hr.db` giữa Web và bot. Nhân viên chọn **Tài khoản → Liên kết Telegram** trên Web, tạo liên kết,
mở bot và bấm **Start** trong cuộc trò chuyện riêng. Mã có hiệu lực 10 phút và chỉ dùng một lần.
Khi truy cập từ ngoài localhost, Web yêu cầu phiên đăng nhập bằng mật khẩu riêng đã cấp cho nhân viên.
Nếu hồ sơ đã liên kết, chọn **Gỡ liên kết** trong cùng popup để ngừng nhận diện hồ sơ cũ.
Thao tác này vô hiệu hóa cả ánh xạ cục bộ của hồ sơ đó, sau đó có thể liên kết từ tài khoản Web khác.

### Bước 3 — Khởi chạy bot
- **Cách 1 — Chạy nhanh trọn bộ (khởi chạy kèm demo backend nội bộ tại `OPSAGENT_API_URL`):**
  ```bash
  python -m opsagent.bot --with-demo-api --with-hr
  ```
  Chế độ này tự bật backend Orchestrator + RAG (`UC-01`, `UC-02`) kèm `HRWorkflow` (`UC-03`). Backend cần LLM thật như web (cùng cấu hình `LLM_PROVIDER`/`LLM_API_KEY`); không còn chế độ offline. Provider `fake` chỉ dùng trong test (cần `OPSAGENT_ALLOW_FAKE_LLM=1`).
- **Cách 2 — Nối tới backend API chạy riêng bên ngoài:**
  Đặt `OPSAGENT_API_URL` và `OPSAGENT_GATEWAY_SECRET` trùng nhau ở cả backend và `.env`, sau đó chạy:
  ```bash
  python -m opsagent.bot
  ```
- **Lệnh hỗ trợ trong chat:** `/start`, `/help`, `/status <run_id>`, `/approvals` (hoặc `/duyet`), cùng nút inline `✅ Duyệt` / `❌ Từ chối` (chỉ hiển thị/cho phép đúng `approver_user_id` bấm).
- **Phạm vi đẩy thẻ duyệt tự động:** Bot chủ động gửi thẻ kèm nút inline tới `approver_user_id` với yêu cầu phát sinh từ lượt chạy tạo trên Telegram; các yêu cầu tạo từ Web hoặc từ Scheduler (UC-06) được người duyệt xem và xử lý qua lệnh `/approvals` trên bot hoặc hàng đợi `/approvals` trên Web.

---

## 5. Tài khoản thử nghiệm (dữ liệu hư cấu)

### 5.1. Mã đăng nhập nhanh trên Workspace (`opsagent.api.app`, cổng `8000`)

| Mã đăng nhập | `employee_id` | Phòng ban / Vai trò / Chi nhánh | Mục đích thử nghiệm |
|---|---|---|---|
| `taixe` | `emp_driver_001` | `ops` / `driver` / `kho_go_vap` | Tài xế: xem chuyến được giao và cập nhật giao nhận tại `/transfers` |
| `nhanvien-kho` | `emp_010` | `ops` / `warehouse` / `kho_go_vap` | Nhân viên kho: soạn hàng và bàn giao chuyến tại `/transfers` |
| `nhanvien-012` | `emp_012` | `ops` / `staff` / `q1` | Nhân viên Quán Q1 gửi đơn nghỉ phép (trong `data/hr/` còn 5 ngày phép) |
| `nhanvien-014` | `emp_014` | `ops` / `staff` / `q1` | Nhân viên Quán Q1 còn 1 ngày phép (test xin vượt phép) |
| `nhanvien-015` | `emp_015` | `ops` / `staff` / `q1` | Nhân viên Quán Q1 đã hết phép |
| `quanly-q1` | `emp_011` | `ops` / `manager` / `q1` | Quản lý Quán Q1 — duyệt đơn nghỉ của nhân viên Q1 |
| `quanly-q3`, `nhanvien-q3` | `emp_016`, `emp_017` | `ops` / `manager`, `staff` / `q3` | Quản lý và nhân viên Quán Q3 |
| `quanly-binhthanh`, `nhanvien-binhthanh` | `emp_021`, `emp_022` | `ops` / `manager`, `staff` / `binh_thanh` | Quản lý và nhân viên Quán Bình Thạnh |
| `quanly-phunhuan`, `nhanvien-phunhuan` | `emp_026`, `emp_027` | `ops` / `manager`, `staff` / `phu_nhuan` | Quản lý và nhân viên Quán Phú Nhuận |
| `quanly-thuduc`, `nhanvien-thuduc` | `emp_031`, `emp_032` | `ops` / `manager`, `staff` / `thu_duc` | Quản lý và nhân viên Quán Thủ Đức |
| `quanly-kho` | `emp_009` | `ops` / `manager` / `kho_go_vap` | Quản lý Kho Gò Vấp — kiểm tra chặn duyệt chéo chi nhánh Q1 |
| `nhansu` | `emp_002` | `hr` / `manager` / `hq` | Trưởng phòng HR — xem báo cáo bất thường chấm công |
| `giamdoc` | `emp_001` | `ops` / `director` / `hq` | Giám đốc — xem `/agents`, `/evals` và dữ liệu toàn công ty |

### 5.2. Danh tính mẫu cho `telegram_mapping.local.json` & Web Dev (`runs_app`, cổng `8001`)

Trên màn hình `http://127.0.0.1:8001` (khi `OPSAGENT_DEV=1`), bạn có thể nhập trực tiếp `user_id`, `department`, `role` trên form (hoặc truyền header `X-Dev-User-Id`). Khi dùng Telegram, Gateway tra `employee_id` trong `var/hr.db` / `data/company/employees.json`:

| `employee_id` | Họ tên hư cấu | Phòng ban | Vai trò | Chi nhánh | Dùng để test |
|---|---|---|---|---|---|
| `emp_001` | Nhân vật An Mộc | `ops` | `director` | `hq` | Giám đốc: duyệt lệnh chi `> 20 triệu`, job tần suất cao, vượt phạm vi chi nhánh |
| `emp_002` | Nhân vật Bình Mộc | `hr` | `manager` | `hq` | Trưởng phòng Nhân sự: đọc bảng lương, báo cáo HR |
| `emp_003` | Nhân vật Chi Mộc | `hr` | `staff` | `hq` | Nhân viên HR (`telegram_mapping.example.json` trỏ tới mã này) |
| `emp_004` | Nhân vật Dung Mộc | `finance` | `manager` | `hq` | Kế toán trưởng: duyệt lệnh chi `<= 20 triệu` |
| `emp_005` | Nhân vật Giang Mộc | `finance` | `staff` | `hq` | Nhân viên Kế toán: xử lý hoá đơn, tạo đề xuất thanh toán |
| `emp_006` | Nhân vật Hạ Mộc | `sales` | `manager` | `hq` | Trưởng phòng Kinh doanh |
| `emp_009` | Nhân vật Minh Mộc | `ops` | `manager` | `kho_go_vap` | Quản lý Kho Gò Vấp |
| `emp_011` | Nhân vật Phúc Mộc | `ops` | `manager` | `q1` | Quản lý Quán Quận 1 (duyệt nghỉ phép nhân viên Q1) |
| `emp_012` | Nhân vật Quỳnh Mộc | `ops` | `staff` | `q1` | Nhân viên Quán Quận 1 (hết phép trong seed chung `var/hr.db`) |
| `emp_017` | Nhân vật Xuân Mộc | `ops` | `staff` | `q3` | Nhân viên Quán Quận 3 (`emp_017` cũng là `user_id` mặc định của `dev_identity()`) |
| `emp_018` | Nhân vật Yến Mộc | `sales` | `staff` | `q3` | Nhân viên Bán hàng Quán Quận 3 |

---

## 6. Chạy Eval, Demo CLI, Trace/Audit & Kiểm tra CI

```bash
# Kiểm tra schema & số lượng eval case (không chạy model)
python -m evals.run --check

# Chạy eval theo từng UC
python -m evals.run --uc UC-01
python -m evals.run --uc UC-02
python -m evals.run --uc UC-03
python -m evals.run --uc UC-04
python -m evals.run --uc UC-06

# Chạy toàn bộ các UC đã có scorer
python -m evals.run --all

# Chạy bộ case tấn công chung (UC-01..UC-06)
python -m evals.attacks

# Demo hỏi đáp RAG (UC-02) trên terminal (xem kịch bản chi tiết ở docs/uc/UC-02-demo.md)
python scripts/uc02_demo.py --step 1
python scripts/uc02_demo.py --embedder hash

# Xem trace một lượt chạy & kiểm tra toàn vẹn hash chain audit log
python scripts/trace_view.py <run_id>
python scripts/trace_view.py --verify-audit

# Bộ kiểm tra chất lượng trước khi mở PR (khớp .github/workflows/ci.yml)
python -m ruff check .
python -m ruff format --check .
python scripts/check_skills.py
python -m evals.run --check
python -m pytest -q

# Kiểm tra cấu trúc kho tri thức bổ sung (chạy khi chỉnh sửa data/kb/)
python scripts/validate_kb.py
```

---

## 7. Cấu trúc thư mục

| Thư mục / Tệp | Nội dung |
|---|---|
| `agents/` | Cấu hình từng agent (`<dept>/agent.yaml`) và system prompt (`hr/prompt.md`…) |
| `skills/` | Các skill theo chuẩn contract (`leave-request-review`, `invoice-reconciliation`, `weekly-ops-report`) |
| `src/opsagent/` | Mã nguồn chính: `api/`, `bot/`, `core/`, `finance/`, `gateway/`, `graph/`, `hr/`, `mcp/`, `policy/`, `rag/`, `scheduler/` |
| `data/` | Dữ liệu hư cấu: `company/`, `hr/`, `kb/`, `invoices/` |
| `evals/` | Eval runner (`run.py`, `attacks.py`), case YAML theo từng UC (`cases/UC-xx/`), `scorers/`, `dashboard.py` |
| `scripts/` | `seed.py`, `check_skills.py`, `validate_kb.py`, `trace_view.py`, `uc02_demo.py`, `company_identity.py` |
| `config/` | Cấu hình policy RBAC và giới hạn scheduler (`config/policy.yaml`) |
| `docs/` | Kế hoạch (`plan.md`), hợp đồng (`contracts.md`), spec từng UC (`uc/`), báo cáo eval (`reports/`), thiết kế (`design-notes.md`) |
| `web/` | Giao diện tĩnh của `opsagent.api.app` (khung chung `app.css`/`app.js`; `home.html`, `hr.html`, `inventory.html`, `invoices.html`, `jobs.html`, `sop.html`, `audit.html`, `agents.html`, `evals.html`) |
| `tests/` | Bộ kiểm thử đơn vị và tích hợp theo từng phân hệ |

### Demo CRM và báo giá (UC-05)

Sau khi seed dữ liệu demo, mở `/sales` bằng tài khoản `banhang`. Tra `cust_001`, chọn SKU `CF-01`, tính và lưu báo giá. Chiết khấu trên 10% chờ tài khoản `truongbanhang` duyệt tại `/approvals`. Sau khi được duyệt, lưu lại cùng thông số để tải DOCX và email nháp EML. Xem [hướng dẫn UC-05](docs/uc/UC-05.md).
