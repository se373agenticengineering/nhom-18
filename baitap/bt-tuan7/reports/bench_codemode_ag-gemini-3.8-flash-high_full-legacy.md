# Benchmark Code Mode vs native tool calling

> **Kết quả CŨ (bản `bec43b2`), giữ nguyên làm bằng chứng — chưa qua các sửa chấm điểm/phân loại lỗi.** Model `ag/gemini-3.8-flash-high`, tập đầy đủ, `context_limit`=32000 (theo `.env`), tool_mode `native`; ngày chạy không được ghi lại lúc đó. Hạn chế đã biết: cột "vượt context" chưa phân biệt model/gateway (không lưu lỗi gốc), "Raw log trong history" chỉ dựa vào độ dài tool message. Số quan trọng: ở câu `timeout_gateway_and_auth` native đã tiêu **1,462,480 prompt token** trước khi bị từ chối. Mục "Demo bảo mật" bên dưới có dòng "Đọc ngoài /data qua helper" mô tả quá mức; xem bản mới trong `bench_codemode.md`.

- Model: `ag/gemini-3.8-flash-high`
- Dữ liệu: 101958 dòng log, seed=42
- Prompt tokens = tổng `usage.prompt_tokens` qua mọi lượt gọi LLM của một câu hỏi (agent mới mỗi lần).

| Câu hỏi | Native (prompt tokens) | Code Mode (prompt tokens) | Tiết kiệm | Native đúng? | Code Mode đúng? |
|---|---:|---:|---:|:---:|:---:|
| Service nào có nhiều dòng ERROR nhất? Bao nhiêu dòng? | 8,016 rồi vượt context (request kế tiếp ≈1,089,386 ước lượng, bị từ chối) | 9,068 | — | — | ✔ |
| Liệt kê 3 mã lỗi (code=E....) xuất hiện nhiều nhất trong các dòng ERROR trên mọi service. | 8,029 rồi vượt context (request kế tiếp ≈902,028 ước lượng, bị từ chối) | 9,627 | — | — | ✔ |
| Lần đầu tiên xuất hiện 'connection pool exhausted' là lúc nào, ở service nào? | 7,995 rồi vượt context (request kế tiếp ≈908,222 ước lượng, bị từ chối) | 24,045 | — | — | ✔ |
| request_id nào bị timeout (msg chứa 'timeout') ở cả gateway và auth? Liệt kê tất cả. | 1,462,480 rồi vượt context (request kế tiếp ≈526,968 ước lượng, bị từ chối) | 13,613 | — | — | ✔ |

## Chi tiết

| Câu | Chế độ | Trạng thái | Prompt | Completion | Turn | Thời gian | Raw log trong history |
|---|---|---|---:|---:|---:|---:|:---:|
| `top_error_service` | native | vượt context | 8,016 | 216 | 3 | 24.4s | có |
| `top_error_service` | codemode | ok | 9,068 | 379 | 3 | 23.3s | không |
| `top_error_codes` | native | vượt context | 8,029 | 184 | 3 | 26.7s | có |
| `top_error_codes` | codemode | ok | 9,627 | 443 | 3 | 29.6s | không |
| `pool_exhausted_first` | native | vượt context | 7,995 | 187 | 3 | 26.6s | có |
| `pool_exhausted_first` | codemode | ok | 24,045 | 860 | 6 | 38.8s | không |
| `timeout_gateway_and_auth` | native | vượt context | 1,462,480 | 160 | 6 | 70.2s | có |
| `timeout_gateway_and_auth` | codemode | ok | 13,613 | 1,008 | 4 | 33.8s | không |

Native bị "vượt context" là một kết quả (log quá lớn để đưa vào context), không phải lỗi script.

## Ví dụ code mà model sinh ra

Câu: `top_error_service`

```python
import tools
from collections import Counter
import re

files = tools.list_files("**/*.log")
error_counts = Counter()

# Line format: 2026-10-20T09:15:02.123Z LEVEL service request_id=...
# We can also extract service from the directory name or the line itself.
for f in files:
    content = tools.read_file(f)
    for line in content.splitlines():
        if " ERROR " in line:
            # parse service
            parts = line.split()
            if len(parts) >= 3 and parts[1] == "ERROR":
                error_counts[parts[2]] += 1
            else:
                # fallback or regex
                m = re.search(r'\bERROR\s+(\w+)', line)
                if m:
                    error_counts[m.group(1)] += 1

print("Counts:", dict(error_counts))
```

Output (đây là thứ DUY NHẤT vào context):

```
Counts: {'auth': 433, 'gateway': 402, 'inventory': 383, 'orders': 538, 'payments': 2001}
```

## Demo bảo mật

| Tình huống | Kết quả trả về model |
|---|---|
| Kết nối mạng | `OSError: [Errno 101] Network is unreachable` |
| Ghi vào /data | `OSError: [Errno 30] Read-only file system: '/data/x'` |
| Đọc ngoài /data qua helper | `PermissionError: đường dẫn không hợp lệ (có '..'): ../etc/passwd` |
| Đọc /etc/shadow | `PermissionError: [Errno 13] Permission denied: '/etc/shadow'` |
| Vòng lặp vô hạn | `[timeout: bị dừng sau 5s; hãy tối ưu code hoặc thu hẹp phạm vi]` |
| Cạn RAM | `[exit_code=137 (có thể hết bộ nhớ)]` |
