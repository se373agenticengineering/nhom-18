# Benchmark Code Mode vs native tool calling (tổng hợp)

Mỗi model có **một file riêng**, không ghi đè nhau (`reports/bench_codemode_<model>[_<tool_mode>].md`, kèm `.json`
cùng tên để chạy từng scope riêng mà vẫn gộp được).

| Model | tool_mode | Tập nhỏ | Tập đầy đủ | File |
|---|---|---|---|---|
| `ag/gemini-3.8-flash-high` | native | **chưa chạy** | có (kết quả cũ, trước khi sửa chấm điểm) | [bench_codemode_ag-gemini-3.8-flash-high_full-legacy.md](bench_codemode_ag-gemini-3.8-flash-high_full-legacy.md) |
| (model thật, chạy lại bằng lệnh bên dưới) | native | cần chạy | cần chạy | `bench_codemode_<model>.md` |

> **Trạng thái:** khi sửa lần này, endpoint LLM trong `.env` (`http://localhost:20128/v1`) không chạy nên **chưa có số liệu
> mới với model thật** cho tập nhỏ lẫn tập đầy đủ. Đường ống đã kiểm chứng bằng model giả (`--offline`, Docker thật), số
> offline KHÔNG dùng làm số liệu báo cáo. Mục "% tiết kiệm thật" dưới đây vì vậy **chưa có**; xem "Cách chạy".

## Cách chạy

```bash
docker build -t bt-tuan7-sandbox:latest codemode            # build image (lần đầu, và sau khi sửa runtime/tools.py)
python scripts/gen_logs.py --out data/logs --seed 42         # tập đầy đủ ~102k dòng
python scripts/gen_logs.py --subset                          # tập nhỏ ~1.7k dòng -> data/logs_small (+ _answers.json riêng)
python scripts/bench_codemode.py --scope subset              # % tiết kiệm thật (native vẫn trả lời được)
python scripts/bench_codemode.py --scope full                # native "vượt context" + ước lượng request bị từ chối
python scripts/bench_codemode.py                             # cả hai
```

Kết quả ghi vào `reports/bench_codemode_<model>.md`. Mỗi bảng ghi model, tool_mode, ngày chạy, `context_limit`,
`max_turns`, tool đã gọi theo thứ tự, raw log trong history (theo nội dung), và **nguyên văn lỗi** (cắt ~200 ký tự).

## Cách đọc số liệu

- **Tập nhỏ**: % tiết kiệm chỉ tính khi **cả native và Code Mode cùng trả lời đúng**; sai thì ghi `— (native sai)`.
- **Tập đầy đủ**: native bị provider/gateway từ chối request; `prompt tokens` chỉ cộng các lượt thành công (request bị từ chối
  không có `usage`), nên **không so trực tiếp** với Code Mode. Bảng thêm ước lượng kích thước request bị từ chối
  (`estimate_tokens(history)`) và một **cận dưới** của % tiết kiệm = `1 − codemode / (native_thành_công + request_bị_từ_chối)`.
  `context_limit` của agent không chặn gì; chính provider/gateway từ chối.
- Trạng thái lỗi tách ba loại: `vượt context (model)`, `payload quá lớn (413/gateway)`, `lỗi khác` (cùng `hết turn`).
- Raw log trong history: một tool result (role `tool`, hoặc role `user` bắt đầu `[Kết quả tool` ở prompt mode) có
  ≥ 20 dòng khớp format log. Không còn dựa vào độ dài.
- Chấm điểm: `top_error_codes` đúng tập 3 mã + đúng thứ tự + đúng số lượng từng mã; `pool_exhausted_first` đúng ngày + giờ +
  service; `top_error_service` đúng service + số, và nếu nêu nhiều service phải chỉ rõ service đứng đầu.

## Số liệu đã có (kết quả cũ, flash-high, tập đầy đủ)

Native tiêu **1,462,480** prompt token ở câu `timeout_gateway_and_auth` trước khi bị từ chối; ở ba câu còn lại bị từ chối
sau ~8k token với request kế tiếp ước lượng ~0,9M–1,1M token. Code Mode trả lời đúng cả 4 câu với 9k–24k token. Chi tiết
và hạn chế của bản cũ: file `..._full-legacy.md`.

## Ví dụ code + output

Xem file kết quả của từng model (mục "Ví dụ code mà model sinh ra"). Ví dụ từ lần chạy cũ (flash-high) nằm trong file
`..._full-legacy.md`.

## Demo bảo mật (chạy thật trong sandbox, 2026-10-27)

**Ranh giới bảo mật thật là container**: `--network none`, `--read-only`, `--tmpfs /tmp:size=16m`, `--user 1000:1000`,
`--cap-drop ALL`, `no-new-privileges`, giới hạn RAM/CPU/pids, log mount `readonly`. Helper `tools.py` **chỉ là tiện ích**
cho model (chặn `..`, symlink ra ngoài, đọc `DATA_ROOT` một lần lúc import); code của model vẫn có thể gọi `open()` thẳng
và thấy filesystem *của container* (không thấy máy host). Helper không được dùng làm lý lẽ bảo mật.

| Tình huống | Kết quả trả về model |
|---|---|
| Kết nối mạng | `OSError: [Errno 101] Network is unreachable` |
| Ghi vào /data | `OSError: [Errno 30] Read-only file system: '/data/x'` |
| Helper chặn '..' (tiện ích, không phải ranh giới) | `PermissionError: đường dẫn không hợp lệ (có '..'): ../etc/passwd` |
| Đổi DATA_ROOT sau khi import helper | `FileNotFoundError: [Errno 2] No such file or directory: '/data/etc/hostname'` (root vẫn là /data) |
| Đọc /etc/shadow (quyền OS của user 1000) | `PermissionError: [Errno 13] Permission denied: '/etc/shadow'` |
| open() thẳng /etc/hostname (file của chính container) | đọc được hostname container — không phải dữ liệu host |
| Vòng lặp vô hạn | `[timeout: bị dừng sau 5s; hãy tối ưu code hoặc thu hẹp phạm vi]` |
| Cạn RAM | `[exit_code=137 (bị SIGKILL, có thể hết bộ nhớ)]` |

Lưu ý: code của model có thể đặt `os.environ["DATA_ROOT"]` *trước* `import tools` trong tiến trình của nó; điều đó chỉ đổi
phạm vi của helper trong chính container read-only đó, nên là lý do thêm để không coi helper là ranh giới.
