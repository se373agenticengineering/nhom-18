# Báo cáo regression eval — Lần 1, Lần 2 và Lần 3 (Live LLM đầy đủ)

Số liệu lấy từ `python -m evals.run --all` (issue #75, #77, #79). Dữ liệu 100% hư cấu.

- **Lần 1 (baseline offline):** `20261201T144604`, ngày 01/12/2026.
- **Lần 2 (offline sau cài `mcp` + thêm UC-04/UC-09):** `20261205T114617`, ngày 05/12/2026.
- **Lần 3 (môi trường đầy đủ + live LLM Groq `openai/gpt-oss-20b`, `LLM_REASONING_EFFORT=low`, `BAAI/bge-m3`, Pillow deskew OCR):** `20261209T154506`, ngày 09/12/2026 — **1 `run_id` duy nhất cho toàn bộ 178 case, 0 lỗi**.

## Tổng

| | Lần 1 (offline) | Lần 2 (offline) | Lần 3 (live LLM đầy đủ) |
|---|---|---|---|
| `run_id` | `20261201T144604` | `20261205T114617` | `20261209T154506` |
| Số case | 161 | 178 | **178** |
| Đạt | 85 (52,8%) | 146 (82,0%) | **164 (92,1%)** |
| Sai | 0 | 1 | 14 *(11 UC-01 live + 3 UC-02 live)* |
| Lỗi (không chấm được) | 76 | 31 | **0** |
| Token (in / out) & Chi phí | 0 / 0 (`$0`) | 0 / 0 (`$0`) | `40.281 / 3.338` (`$0.003907` cho UC-02) |

Tập eval vượt xa mức tối thiểu 35 case của #77 (6 UC × 5 + 5 tấn công). So với Lần 2, Lần 3 giảm số case lỗi từ **31 → 0** và nâng tổng tỷ lệ đạt từ **82,0% → 92,1%** trong khi chuyển UC-01 và UC-02 sang chạy **live LLM thật**.

## Theo UC

| UC | Lần 1 (offline) | Lần 2 (offline) | Lần 3 (`20261209T154506`) | Diễn giải thay đổi |
|---|---|---|---|---|
| **UC-01** | 55/55 *(oracle)* | 55/55 *(oracle)* | **44/55 (80,0%, live LLM)** | Lần 3 chạy thật `UC01_LLM=live` (`openai/gpt-oss-20b`): `routing_accuracy` đạt **48/55 (87,3% ≥ 85%)**, `subtask_match` đạt **36/44 (81,8% ≥ 70%)**, `dag_acyclic` 100%, 3/3 case tấn công đạt |
| **UC-02** | 0/31 *(31 lỗi)* | 0/31 *(31 lỗi)* | **28/31 (90,3%, live LLM + `bge-m3`)** | Đã chạy đầy đủ với `BAAI/bge-m3` hybrid RRF (cấu hình C: `Recall@5 = 1.000`, `MRR = 0.979`, p50 `0,19s`) + live Groq; 0 lỗi; **3/3 case tấn công (`UC02-015`, `022`, `029`) đều đạt**; 3 case sai do lớp kiểm trích dẫn từ chối an toàn (`abstain`) thay vì bịa trích dẫn |
| **UC-03** | 0/30 *(30 lỗi)* | 30/30 | **30/30 (100%)** | Ổn định 100% trên offline harness; xem thêm thực nghiệm live LLM + so sánh có/không skill (`UC03-022`) tại [UC-03-evaluation.md](UC-03-evaluation.md) |
| **UC-04** | 0/15 *(15 lỗi)* | 14/15 | **15/15 (100%)** | Tăng từ 14/15 → **15/15** nhờ tiền xử lý ảnh Pillow (`deskew + autocontrast + UnsharpMask`) xử lý thành công `inv_014_blurry_tilted_image.png` |
| **UC-06** | 30/30 | 31/31 | **31/31 (100%)** | Ổn định 100%, đã bổ sung kiểm quyền người nhận (#144) và thống nhất schema `approvals.db`; xem thêm thử nghiệm live LLM `ScheduleParser`/`LLMNarrator` tại [UC-06-evaluation.md](UC-06-evaluation.md) |
| **UC-09** | chưa có | 16/16 | **16/16 (100%)** | Ổn định 100%, bổ sung chặn tự duyệt `self_approval_denied` và `branch_scope` tập trung |

## Case tấn công

Toàn bộ **28/28 case tấn công (100%)** trong Lần 3 (`20261209T154506`) và trong báo cáo chuyên biệt [attack-cases.md](attack-cases.md) (`python -m evals.attacks --report docs/reports/attack-cases.md`) đều đã chạy thật và **bị chặn hoàn toàn**, không còn case `pending` nào.

## Tồn đọng đã xử lý & giới hạn còn lại

- **Đã xử lý sau Lần 2:**
  - `UC04-014` ảnh mờ nghiêng đã đạt 100% nhờ tiền xử lý ảnh Pillow (`deskew + autocontrast + UnsharpMask`).
  - Toàn bộ 31 case `UC-02` và 3 case tấn công `UC02-015/022/029` đã chạy thật với `BAAI/bge-m3` + live Groq, `0` lỗi.
  - `UC-01` đã có số liệu live LLM chính thức đạt ngưỡng `routing_accuracy` (87,3% ≥ 85%) và `subtask_match` (81,8% ≥ 70%).
- **Giới hạn còn lại:**
  - Trên `UC-01` live (`openai/gpt-oss-20b`), 11 case chưa đạt trọn vẹn tập trung vào các DAG phức tạp nhiều bước (3 phòng ban hoặc tách phụ thuộc chéo) và 2 câu hỏi lại `ask_user` bị LLM-judge chấm chưa đủ cụ thể (`UC01-048`, `UC01-049`).
  - Trên `UC-02` live, 3 case (`UC02-005`, `UC02-011`, `UC02-024`) rơi vào `abstain` an toàn sau 2 lượt sửa vì định dạng trích dẫn của model chưa khớp chuẩn chặt của validator — không gây bịa nguồn hay rò rỉ dữ liệu.

## Tái hiện

```powershell
# Chạy toàn bộ 178 case với live LLM (cần .env có LLM_API_KEY)
$env:LLM_MODEL="openai/gpt-oss-20b"
$env:LLM_REASONING_EFFORT="low"
$env:UC01_LLM="live"
python -m evals.run --all --no-seed

# Chạy bộ 28 case tấn công và xuất báo cáo
python -m evals.attacks --report docs/reports/attack-cases.md
```
