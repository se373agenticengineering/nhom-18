# Hướng dẫn test — Challenge B2: Code Mode + Docker sandbox

Tất cả lệnh chạy từ thư mục `baitap/bt-tuan7` (PowerShell). Báo cáo kết quả: [bao-cao.md](bao-cao.md).

## 0. Chuẩn bị

```powershell
cd baitap/bt-tuan7
py -3.13 -m venv .venv            # hoặc python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Bật **Docker Desktop** và đợi tới khi báo "running". Kiểm tra:

```powershell
docker info
```

In ra phần `Server:` là Docker đang chạy. Chỉ có `Client:` kèm lỗi kết nối là chưa bật. Docker không bắt buộc cho các bước 1–2, nhưng thiếu Docker thì các test sandbox bị skip.

## 1. Unit test (không gọi LLM)

```powershell
python -m pytest -q tests/test_codemode.py
```

Kết quả đúng khi có Docker: **30 passed, 1 skipped** (khoảng 30 giây). Test skip duy nhất là test symlink, vì Windows thường không cho tạo symlink khi thiếu quyền admin. Không có Docker thì 13 test sandbox tự skip, phần còn lại vẫn pass.

Chạy toàn bộ test của repo:

```powershell
python -m pytest -q
```

Kết quả đúng khi có Docker: **98 passed, 1 skipped**.

## 2. Sinh log giả

```powershell
python scripts/gen_logs.py --out data/logs --test-log
```

- Tạo 15 file `data/logs/<service>/<ngày>.log` (khoảng 102k dòng) và `data/logs/_answers.json` (đáp án đúng).
- Chạy lại cùng `--seed 42` cho file giống hệt từng byte.
- `--test-log` thêm `data/auth.test.log` (~7000 dòng, 3 test FAILED) cho B1; file nằm ngoài `data/logs` nên không lẫn vào dữ liệu B2.

Đáp án mong đợi (seed 42): `payments` có 2001 dòng ERROR; 3 mã lỗi nhiều nhất là `E1003`, `E1001`, `E3001`; `connection pool exhausted` đầu tiên lúc `2026-10-19T14:55:08.012Z` ở `payments`; 4 request_id timeout ở cả gateway và auth.

## 3. Build image sandbox

```powershell
docker build -t bt-tuan7-sandbox:latest codemode
```

Lần đầu mất vài phút (tải image nền). Bỏ qua bước này cũng được vì `run_code` tự build khi chưa có image.

## 4. Thử sandbox bằng tay

Dán nguyên khối này vào PowerShell (dùng here-string để khỏi lỗi dấu ngoặc kép):

```powershell
@'
from codemode.plugin import CodeModePlugin
p = CodeModePlugin("data/logs")
print(p.run('import tools; print(len(tools.list_files("**/*.log")))'))
'@ | python -
```

Kết quả đúng: `15`.

Thử các tình huống bị chặn: thay đoạn code trong `p.run('...')` bằng các dòng dưới. Mỗi cái trả lỗi hoặc ghi chú, không làm sập chương trình.

| Muốn thử | Code đưa vào `p.run(...)` | Kết quả đúng |
|---|---|---|
| Mạng | `import socket; socket.create_connection(("1.1.1.1",80),timeout=3)` | `OSError: ... Network is unreachable` |
| Ghi `/data` | `open("/data/x","w")` | `Read-only file system` |
| Đọc ngoài `/data` | `import tools; tools.read_file("../etc/passwd")` | `PermissionError` |
| Vòng lặp vô hạn | `while True: pass` | `[timeout: bị dừng sau 30s ...]` (đợi 30 giây) |
| Cạn RAM | `x = bytearray(2*1024**3)` | `[exit_code=137 (có thể hết bộ nhớ)]` |

Thử Docker tắt: tắt Docker Desktop rồi chạy lại khối lệnh đầu của bước này. Kết quả đúng là chuỗi `ERROR: Docker không sẵn sàng ...`, không có exception.

## 5. Benchmark giả lập (không cần API key)

```powershell
python scripts/bench_codemode.py --offline --out data/bench_offline.md
```

Mở `data/bench_offline.md`: native ghi "vượt context", Code Mode đúng 4/4, cuối file có bảng demo bảo mật. Số liệu này là **mô phỏng** (model giả, token ước lượng), chỉ để kiểm tra đường ống, không dùng làm số liệu báo cáo.

## 6. Benchmark thật với LLM

```powershell
copy .env.example .env
```

Sửa `.env`: điền `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` (dùng model cloud đủ mạnh, vì model local nhỏ viết code kém). Rồi chạy thử một câu trước để tốn ít token:

```powershell
python scripts/bench_codemode.py --only top_error_service --no-security --out data/bench_try.md
```

Kết quả đúng: dòng `native` ghi `vượt context` hoặc `lỗi`, dòng `codemode` ghi `ok ... đúng=True`. Nếu ổn thì chạy đủ 4 câu và demo bảo mật:

```powershell
python scripts/bench_codemode.py --out reports/bench_codemode.md
```

Lưu ý: chế độ native sẽ gửi cả file log lên LLM cho tới khi bị từ chối vì vượt context, nên có thể tốn hàng trăm nghìn token mỗi câu. Với lỗi `404 model_not_found`, hãy kiểm tra lại `LLM_MODEL` có đúng tên model của endpoint không.

## 7. Lỗi thường gặp

| Triệu chứng | Nguyên nhân / cách xử lý |
|---|---|
| `.venv\Scripts\python` không tìm thấy | Đang đứng sai thư mục; `cd` vào `baitap/bt-tuan7` |
| `ModuleNotFoundError: httpx` | Chưa `pip install -r requirements.txt` |
| 13 test bị skip | Docker chưa chạy; bật Docker Desktop |
| `UnicodeEncodeError` khi in tiếng Việt | Console Windows dùng cp1252; script đã tự đặt UTF-8, nếu chạy lệnh `python -c` riêng thì đặt `PYTHONIOENCODING=utf-8` |
| `404 model_not_found` | `LLM_MODEL` trong `.env` không có trong endpoint |
