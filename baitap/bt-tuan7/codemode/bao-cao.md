# Kết quả — Challenge B2: Code Mode + Docker sandbox (Người 4)

**Trạng thái ngày 27/10/2026:** phần B2 đã cài đặt đủ theo `docs/tasks/B2-codemode.md` (commit `bec43b2`, nhánh `baitap/bt-tuan7-codemode`, chưa push). `python -m pytest -q` pass **98 passed, 1 skipped** (có Docker; test skip duy nhất là test symlink, Windows không tạo được symlink khi thiếu quyền). Riêng `tests/test_codemode.py`: 30 passed, 1 skipped. Benchmark đã chạy với LLM thật (`ag/gemini-3.8-flash-high`, endpoint OpenAI-compatible cục bộ).

## 1. Mục tiêu

Agent trả lời câu hỏi trên **nhiều file log** mà **raw log không đi vào context** (slide 28–33). Model trả tool call `run_code` kèm chương trình Python; runtime chạy chương trình trong sandbox, chương trình tự đọc/tổng hợp log, model chỉ nhận **stdout cuối cùng**. So sánh `usage.prompt_tokens` với native tool calling (tool trả toàn bộ nội dung file về context).

## 2. File đã làm

| File | Nội dung |
|---|---|
| `scripts/gen_logs.py` | Sinh 5 service × 3 ngày, ~102k dòng, có sự cố cài sẵn; ghi `_answers.json` (tính lại bằng cách đọc file, không lấy từ tham số); cờ `--test-log` sinh `auth.test.log` ~7000 dòng, 3 test FAILED cho B1 |
| `codemode/Dockerfile` | `python:3.13.5-slim-bookworm` (pin tag), user uid/gid 1000, chỉ copy `runtime/tools.py` |
| `codemode/runtime/tools.py` | Helper SDK trong container: `list_files`, `read_file`, `grep`; chỉ đọc dưới `/data`, chặn `..`, glob thoát root và symlink trỏ ra ngoài; `DATA_ROOT` đọc từ biến môi trường để test ngoài container |
| `codemode/sandbox.py` | `docker_available`, `image_exists`, `build_image`, `ensure_image`, `run_python` (gọi docker CLI bằng `subprocess`, không dùng docker-py) |
| `codemode/plugin.py` | `CodeModePlugin` (tool `run_code`) và `NativeLogToolsPlugin` (`list_logs`, `read_log`, baseline) |
| `scripts/bench_codemode.py` | Chạy 2 agent mới cho mỗi câu hỏi, chấm đúng/sai với `_answers.json`, xuất bảng Markdown + ví dụ code + demo bảo mật; cờ `--offline` (model giả, chỉ kiểm tra đường ống) |
| `tests/test_codemode.py` | 31 test (6 mục "Test bắt buộc" + test bảo mật, flood, chấm điểm, lời giải tham chiếu chạy trong sandbox thật) |

Không sửa `agent/` hay thư mục của người khác. Chỉ dùng stdlib + `requirements.txt`.

## 3. Dữ liệu log

- `python scripts/gen_logs.py --out data/logs --seed 42`: 15 file `data/logs/<service>/<YYYY-MM-DD>.log`, **101.958 dòng** (~11 MB). Chạy lại cùng seed cho file **giống hệt từng byte** (đã kiểm bằng md5).
- Format: `2026-10-20T09:15:02.123Z LEVEL service request_id=req-xxxxxxxx code=E1234 msg="..." latency_ms=123`. Dòng INFO có `code=-`.
- Sự cố cài sẵn:
  - `payments` có ERROR vượt trội, kèm đợt `connection pool exhausted` bắt đầu ở một thời điểm cố định và kéo dài 45 phút; `orders` nhắc lại hệ quả **sau** đó (để "lần đầu tiên" vẫn thuộc `payments`).
  - 4 `request_id` timeout ở cả `gateway` và `auth`, cùng các id mồi nhử chỉ xuất hiện một phía hoặc không timeout.
- Đáp án (`_answers.json`, seed 42):

| Câu | Đáp án |
|---|---|
| Service nhiều ERROR nhất | `payments`, 2001 dòng (hạng 2 là `orders`, 538) |
| 3 mã lỗi ERROR nhiều nhất | `E1003` (1349), `E1001` (453), `E3001` (383) |
| `connection pool exhausted` đầu tiên | `payments`, `2026-10-19T14:55:08.012Z` |
| request_id timeout ở cả gateway và auth | `req-3203cf12`, `req-53a99d33`, `req-aa0f0d83`, `req-b9357be4` |

Test đếm lại đáp án bằng code độc lập (regex/Counter thô, không dùng parser của generator) và kiểm đáp án là duy nhất (hạng 3 ≠ hạng 4 của mã lỗi, hạng 1 ≠ hạng 2 của service).

## 4. Sandbox

```text
docker run --rm --name bt7-sbx-<random> --pull never
  --network none --read-only --tmpfs /tmp:size=16m
  --memory 256m --memory-swap 256m --cpus 0.5 --pids-limit 64
  --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges
  --mount type=bind,source=<log_dir>,target=/data,readonly
  --mount type=bind,source=<thư mục tạm chứa main.py>,target=/work,readonly
  bt-tuan7-sandbox:latest python /work/main.py
```

- Code của model được ghi vào thư mục tạm rồi mount **read-only**; không bao giờ chạy trên máy host.
- `--mount` thay `-v` để không nhầm dấu `:` trong đường dẫn Windows (`C:\...`) và lỗi rõ khi source không tồn tại. `--pull never` để không vô tình pull một image trùng tên từ Docker Hub.
- Timeout (mặc định 30 s): `docker kill` theo `--name`, `timed_out=True`, `exit_code=124`.
- Stdout/stderr cắt ở 4000 ký tự, `truncated=True`. Có thêm ngưỡng cứng 2 MB đọc từ container: vượt là kill ngay (chống output flood làm đầy RAM host).
- `ensure_image`: lần đầu tự build image nếu máy chưa có.
- Docker tắt hoặc thiếu → `run_code` trả `ERROR: Docker không sẵn sàng ...`, agent **không crash** và chạy tiếp (có test).
- Model hay bọc code trong ```` ```python ```` → plugin tự bỏ rào trước khi chạy.

### Kết quả demo bảo mật

Chạy bằng `CodeModePlugin` với timeout 5 s (nằm trong `reports/bench_codemode.md`):

| Tình huống | Kết quả trả về model |
|---|---|
| Kết nối mạng (`socket.create_connection(("1.1.1.1", 80))`) | `OSError: [Errno 101] Network is unreachable` |
| Ghi vào `/data` | `OSError: [Errno 30] Read-only file system: '/data/x'` |
| Đọc ngoài `/data` qua helper (`../etc/passwd`) | `PermissionError: đường dẫn không hợp lệ (có '..')` |
| Đọc `/etc/shadow` | `PermissionError: [Errno 13] Permission denied` |
| Vòng lặp vô hạn | `[timeout: bị dừng sau 5s ...]` |
| Cạn RAM (cấp phát 2 GB, giới hạn 256 MB) | `[exit_code=137 (có thể hết bộ nhớ)]` |

## 5. Kết quả benchmark (LLM thật)

Model `ag/gemini-3.8-flash-high`, `tool_mode=native`, `AGENT_CONTEXT_LIMIT=32000`, `max_turns` 25. Mỗi câu chạy 2 **agent mới** (native và Code Mode). Prompt tokens = tổng `usage.prompt_tokens` qua mọi lượt gọi LLM. Số liệu gốc: `reports/bench_codemode.md`.

| Câu hỏi | Native | Code Mode | Native đúng? | Code Mode đúng? |
|---|---|---|:---:|:---:|
| Service nhiều ERROR nhất | 8.016 token rồi **vượt context** (request kế ≈ 1,09 triệu, bị từ chối) | **9.068** (3 turn) | — | ✔ |
| 3 mã lỗi nhiều nhất | 8.029 rồi **vượt context** (≈ 902 nghìn) | **9.627** (3 turn) | — | ✔ |
| `connection pool exhausted` đầu tiên | 7.995 rồi **vượt context** (≈ 908 nghìn) | **24.045** (6 turn) | — | ✔ |
| request_id timeout ở cả gateway và auth | **1.462.480** rồi **vượt context** (≈ 527 nghìn) | **13.613** (4 turn) | — | ✔ |

Cột "Raw log trong history": native **có**, Code Mode **không** (không tool message nào > 20.000 ký tự).

### Đọc kết quả cho đúng

- **Code Mode đúng cả 4/4**; native **không hoàn thành câu nào**. Provider trả `400 ... input token count exceeds the maximum number of tokens allowed 1048576`: agent native đọc lần lượt các file log và request kế tiếp vượt giới hạn 1.048.576 token của model. Đây là kết quả thật của phương pháp, không phải lỗi script.
- **Không tính được "% tiết kiệm"** vì native không trả lời được. Con số prompt tokens của native (~8.000) chỉ là phần **trước khi bị từ chối** (request bị từ chối không được tính vào usage; cột "≈" là ước lượng ~4 ký tự/token từ history tại thời điểm đó). Câu 4 native đã gửi tới 1,46 triệu token cộng dồn qua các lượt trước khi lỗi.
- **Ở câu dễ, Code Mode không rẻ hơn trước khi native lỗi** (9.068 so với 8.016): phần lớn token là mô tả tool, system prompt và code do model sinh, không phải log. Lợi ích của Code Mode là *hoàn thành được* khi dữ liệu lớn hơn context, không phải tiết kiệm từng lượt.
- **Câu 3 tốn nhất (24.045 token, 6 turn)**, nhiều turn hơn hẳn các câu còn lại (3–4 turn); chưa phân tích nguyên nhân từng lượt.

### Ví dụ code model sinh ra

Câu "Service nào có nhiều dòng ERROR nhất?" (raw log ~102k dòng ở lại trong sandbox):

```python
import tools
from collections import Counter

files = tools.list_files("**/*.log")
error_counts = Counter()
for f in files:
    content = tools.read_file(f)
    for line in content.splitlines():
        if " ERROR " in line:
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "ERROR":
                error_counts[parts[2]] += 1
print("Counts:", dict(error_counts))
```

Output (thứ **duy nhất** vào context):

```text
Counts: {'auth': 433, 'gateway': 402, 'inventory': 383, 'orders': 538, 'payments': 2001}
```

## 6. Kiểm thử

- `python -m pytest -q`: **98 passed, 1 skipped** (toàn repo gồm test core/memory/web; không gọi API thật). Test cần Docker dùng `@pytest.mark.skipif(not docker_available(), ...)`: khi tắt Docker, 13 test sandbox tự skip, phần còn lại vẫn chạy.
- Phủ 6 mục "Test bắt buộc":
  1. `gen_logs` cố định seed: số file, format từng dòng bằng regex, tái lập, `_answers.json` khớp đếm lại.
  2. Helper `tools.py` chạy ngoài container (đặt `DATA_ROOT`), chặn `..`, đường dẫn tuyệt đối ngoài root, glob thoát root, symlink.
  3. `run_python("print(1+1)") == "2"`; chặn mạng; `/data` read-only; `while True: pass` → `timed_out`; giới hạn RAM.
  4. Output 100.000 ký tự → cắt 4000, `truncated=True`; output flood bị kill.
  5. `CodeModePlugin` với FakeClient: kết quả tool đúng bằng stdout, history không chứa raw log.
  6. Mock `docker_available() → False` → tool trả `ERROR:`, agent vẫn chạy tiếp.
- Có thêm test chạy **lời giải tham chiếu của cả 4 câu trong sandbox thật** và chấm bằng `grade()`, để chắc rằng đáp án trong `_answers.json` và bộ chấm khớp nhau.

## 7. Tiêu chí nghiệm thu (spec §6)

- [x] `gen_logs.py --seed 42` tạo lại giống hệt; `_answers.json` đúng (kiểm bằng code độc lập).
- [x] `run_code` đúng cả 4 câu với model thật; raw log không có trong `agent.history`.
- [x] Bảng benchmark: native vượt context, Code Mode hoàn thành (xem mục 5 về cách đọc).
- [x] Không mạng, không ghi được `/data`, không đọc ngoài `/data`, timeout và giới hạn RAM hoạt động.
- [x] Docker tắt → agent nhận `ERROR:` và chạy tiếp.
- [x] `pytest` pass, test Docker skip được khi không có Docker.

## 8. Hạn chế

- **Một model, một lần chạy** (`ag/gemini-3.8-flash-high`): số turn và token của Code Mode phụ thuộc model; không phải thống kê độ tin cậy. Chưa thử model local nhỏ (rủi ro viết code kém đã nêu trong spec §9).
- **Cần Docker Desktop (WSL2 trên Windows)**; máy không chạy được Docker thì `run_code` chỉ trả `ERROR`. Docker không phải yêu cầu của đề (slide chỉ nêu "sandbox, permission check, timeout, resource limit"), mà là lựa chọn của nhóm.
- **Chưa thử `tool_mode=prompt`** cho Code Mode, chưa tích hợp vào Web UI (không thuộc phạm vi spec B2).
- Model đôi khi truyền thừa tham số (ví dụ `reason` cho `list_logs`) gây `TypeError`; registry trả lỗi dưới dạng text và model tự sửa ở lượt sau.
- Native "vượt context" phụ thuộc giới hạn của provider (ở đây 1.048.576 token); với model có context nhỏ hơn, native thất bại sớm hơn nữa.
- Sandbox giới hạn ở mức container thông thường (không phải VM): dùng cho demo/bài tập, không thay thế biện pháp bảo mật cho hệ thống production.

## 9. Cách chạy lại

```powershell
cd baitap/bt-tuan7
pip install -r requirements.txt
python scripts/gen_logs.py --out data/logs --test-log          # log giả + _answers.json
docker build -t bt-tuan7-sandbox:latest codemode               # (tự build lần đầu nếu quên)
python -m pytest -q tests/test_codemode.py                     # cần Docker, thiếu thì skip
python scripts/bench_codemode.py --offline --out data/bench_offline.md   # model giả, không cần API
python scripts/bench_codemode.py --out reports/bench_codemode.md         # model thật (điền .env)
```

`--only <key>` chạy một câu (`top_error_service`, `top_error_codes`, `pool_exhausted_first`, `timeout_gateway_and_auth`); `--no-security` bỏ demo bảo mật. Số liệu `--offline` là mô phỏng, **không** dùng làm số liệu báo cáo.
