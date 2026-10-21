# B2 — Code Mode + Docker sandbox (Người 4)

Nhánh `baitap/bt-tuan7-codemode` · Thư mục `codemode/`, `scripts/gen_logs.py`, `scripts/bench_codemode.py`
· Hạn: **`gen_logs.py` 22/10**, PR **24/10** · Đọc trước [00-quy-uoc-chung.md](00-quy-uoc-chung.md)

## 1. Mục tiêu (slide 28–33)

Agent trả lời câu hỏi trên **nhiều file log** mà **raw log không đi vào context**. Model trả về tool call
`run_code` kèm chương trình; runtime chạy chương trình, chương trình gọi tools, model chỉ nhận kết quả đã xử lý.
Phải **đo input tokens qua `usage`** để chứng minh, so với native tool calling.

Slide 31: chạy code trong runtime riêng chưa phải sandbox bảo mật → cần sandbox, kiểm tra quyền, timeout, giới hạn tài nguyên.

## 2. Phạm vi

Làm: `gen_logs.py` (có đáp án), Docker image, `run_python` sandbox, helper SDK trong container,
`CodeModePlugin` (tool `run_code`), `NativeLogToolsPlugin` (baseline), `bench_codemode.py`, unit test.

Không làm: Web UI, compaction, memory.

## 3. Thiết kế đã chốt

### 3.1 `scripts/gen_logs.py` (làm trước, hạn 22/10)

- 5 service: `gateway, auth, orders, payments, inventory` → `data/logs/<service>/<YYYY-MM-DD>.log`, 3 ngày, tổng ≥ 50k dòng
  (đủ lớn để native tool calling tốn > 100k token).
- Format 1 dòng: `2026-10-20T09:15:02.123Z LEVEL service request_id=req-xxxx code=E1234 msg="..." latency_ms=123`
- LEVEL: phần lớn INFO, ~5% WARN, ~2% ERROR. Mã lỗi từ một tập cố định (vd `E1001 db timeout`, `E2002 token expired`, ...).
- **Sự cố cài sẵn** để có đáp án: một service có ERROR vượt trội; chuỗi `connection pool exhausted` bắt đầu ở một
  thời điểm cụ thể; vài `request_id` timeout ở cả `gateway` và `auth`.
- `--seed` cố định → kết quả lặp lại được. Ghi `data/logs/_answers.json` đáp án cho mọi câu trong `bench_codemode.QUESTIONS`.
- Thêm tùy chọn `--test-log` sinh `auth.test.log` ~7000 dòng có 3 test FAILED cho B1 (Người 3 có thể dùng).

### 3.2 Sandbox (`codemode/sandbox.py`)

```
docker run --rm --network none --read-only --tmpfs /tmp:size=16m
  --memory 256m --cpus 0.5 --pids-limit 64 --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges
  -v <log_dir>:/data:ro -v <tmp_code_dir>:/work:ro
  bt-tuan7-sandbox:latest python /work/main.py
```

- Chạy bằng `subprocess` (không cần thư viện docker). Đặt `--name` ngẫu nhiên để `docker kill` khi quá `timeout_s`.
- Cắt stdout ở `max_output_chars` (4000) và đánh dấu `truncated`. stderr cũng cắt.
- Docker không chạy → `run_code` trả `ERROR: Docker không sẵn sàng ...` (không crash agent).
- Windows: đường dẫn mount dùng absolute path; kiểm tra chạy được trên Docker Desktop + WSL2.
- `codemode/Dockerfile`: pin version image, tạo user 1000, chỉ copy `runtime/tools.py`.

### 3.3 Helper SDK trong container (`codemode/runtime/tools.py`)

`list_files(pattern)`, `read_file(path)`, `grep(pattern, path_glob, max_hits)` — chỉ đọc dưới `/data`, chặn `..`.
Mô tả API này nằm trong `RUN_CODE_DESCRIPTION` để model biết dùng (slide 30: LLM biết API qua tài liệu).

### 3.4 Plugin

| Plugin | Tool | Hành vi |
|---|---|---|
| `CodeModePlugin` | `run_code(code: str)` | chạy trong sandbox, trả stdout (+ `exit_code`, stderr nếu lỗi, ghi chú timeout/truncated) |
| `NativeLogToolsPlugin` | `list_logs()`, `read_log(path: str)` | baseline: trả **toàn bộ** nội dung file vào context |

## 4. File

| File | Việc |
|---|---|
| `scripts/gen_logs.py` | sinh log + `_answers.json` |
| `codemode/Dockerfile`, `codemode/runtime/tools.py` | image + SDK |
| `codemode/sandbox.py` | `docker_available`, `build_image`, `run_python` |
| `codemode/plugin.py` | 2 plugin |
| `scripts/bench_codemode.py` | so sánh token, xuất `reports/bench_codemode.md` |
| `tests/test_codemode.py` | unit test |

## 5. Kịch bản demo / benchmark

Mỗi câu trong `QUESTIONS` chạy **2 agent mới**: `Features(native_log_tools=True)` và `Features(codemode=True)`.
Ghi: `usage_total.prompt_tokens`, `completion_tokens`, số turn, thời gian, đáp án đúng/sai so với `_answers.json`.

| Câu hỏi | Native (prompt tokens) | Code Mode (prompt tokens) | Đúng? |
|---|---|---|---|
| Service nhiều ERROR nhất | … | … | … |

Native có thể vượt context limit → ghi "vượt context" như một kết quả, không coi là lỗi script.
Thêm một demo bảo mật: model (hoặc test) chạy code `import socket; socket.create_connection(("1.1.1.1",80))`
và `open('/data/x','w')` → bị chặn; vòng lặp vô hạn → timeout.

## 6. Tiêu chí nghiệm thu

- [ ] `gen_logs.py --seed 42` tạo lại giống hệt; `_answers.json` đúng (kiểm bằng code độc lập trong test).
- [ ] `run_code` trả kết quả đúng cho cả 4 câu hỏi với model thật; raw log không có trong `agent.history`.
- [ ] Bảng benchmark cho thấy prompt tokens Code Mode nhỏ hơn rõ rệt.
- [ ] Không mạng, không ghi được `/data`, không đọc ngoài `/data`, timeout hoạt động, giới hạn RAM hoạt động.
- [ ] Docker tắt → agent nhận `ERROR:` và vẫn chạy tiếp.
- [ ] `python -m pytest -q` pass (test Docker skip được khi không có Docker).

## 7. Test bắt buộc

1. `gen_logs` với seed cố định: số file, format dòng hợp lệ (regex), `_answers.json` khớp đáp án tính lại.
2. Helper `tools.py` chạy được **ngoài container** khi đặt `DATA_ROOT` tạm (để unit test), chặn `..`.
3. (skipif no docker) `run_python("print(1+1)")` → `"2"`; network bị chặn; ghi `/data` bị chặn; `while True: pass` → `timed_out`.
4. (skipif no docker) output 100k ký tự → cắt, `truncated=True`.
5. `CodeModePlugin` với FakeClient gọi `run_code` → kết quả tool chỉ là stdout.
6. Docker không có (mock `docker_available` → False) → tool trả `ERROR:`.

## 8. Số liệu cho báo cáo

- Bảng benchmark (mục 5), xuất `reports/bench_codemode.md`.
- 1 ví dụ code mà model sinh ra + output.
- Kết quả demo bảo mật.

## 9. Rủi ro

- Model local viết code kém → chạy bench với 1 model cloud; ghi rõ model trong báo cáo.
- Docker Desktop chưa cài / chưa bật WSL2 → làm sớm, báo nhóm nếu máy nào không chạy được.
- Lần chạy đầu chậm do pull image → `build_image` trước khi đo thời gian.

## 10. Prompt cho AI

```text
Bạn đang làm việc trong repo Python tại thư mục baitap/bt-tuan7. Nhiệm vụ: cài đặt Challenge B2 —
Code Mode với Docker sandbox — cùng bộ sinh log giả và benchmark token.

Đọc trước, theo thứ tự:
1. docs/tasks/00-quy-uoc-chung.md
2. docs/tasks/B2-codemode.md (spec chi tiết — làm đúng theo đây)
3. agent/loop.py, agent/tools.py, agent/types.py, agent/llm_client.py, agent/factory.py
4. tests/test_loop.py (mẫu FakeClient)
5. Stub: codemode/sandbox.py, codemode/plugin.py, codemode/runtime/tools.py, codemode/Dockerfile,
   scripts/gen_logs.py, scripts/bench_codemode.py

Làm theo thứ tự:
A. scripts/gen_logs.py trước (người khác đang chờ): đúng format, sự cố cài sẵn, seed cố định, _answers.json
   cho mọi câu trong scripts/bench_codemode.py QUESTIONS (được phép sửa QUESTIONS cho khớp), cờ --test-log.
B. codemode/runtime/tools.py + Dockerfile (python:3.13-slim pin tag cụ thể, user 1000).
   Cho DATA_ROOT đọc từ biến môi trường để unit test chạy được ngoài container.
C. codemode/sandbox.py: dùng subprocess gọi docker CLI với đúng các cờ ở mục 3.2; code ghi vào thư mục tạm
   mount read-only; timeout -> docker kill theo --name; cắt output. Chạy được trên Windows (Docker Desktop).
D. codemode/plugin.py: CodeModePlugin (run_code với RUN_CODE_DESCRIPTION) và NativeLogToolsPlugin.
E. scripts/bench_codemode.py: mỗi câu hỏi chạy 2 agent mới qua build_agent(Features(...)), ghi bảng Markdown
   ra reports/bench_codemode.md, chấm đúng/sai so với _answers.json, bắt lỗi vượt context.

Ràng buộc:
- Giữ nguyên tên class/hàm/tool như stub; muốn đổi thì hỏi tôi.
- Chỉ sửa codemode/, scripts/gen_logs.py, scripts/bench_codemode.py, tạo tests/test_codemode.py.
  KHÔNG sửa agent/ hay thư mục khác.
- Chỉ stdlib + requirements.txt (không dùng thư viện docker-py).
- Không bao giờ để code của model chạy trực tiếp trên máy host (không exec/eval ngoài container).
- Tool lỗi trả "ERROR: ..." chứ không raise.
- tests/test_codemode.py phủ 6 mục "Test bắt buộc"; test cần Docker dùng
  @pytest.mark.skipif(not docker_available(), reason="no docker"). Không gọi API LLM thật.

Làm xong:
1. Chạy `python -m pytest -q` đến khi pass toàn bộ; nếu máy có Docker, chạy cả test sandbox.
2. Tóm tắt: file đã sửa, lệnh build image, cách chạy bench, tiêu chí mục 6 nào chưa đạt/chưa kiểm chứng.
Không commit, không push.
```
