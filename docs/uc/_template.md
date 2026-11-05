# UC-xx — <Tên UC>

> Giữ đúng thứ tự và tên các mục. Giới hạn độ dài ghi trong ngoặc. Chỉ tham chiếu `docs/contracts.md` (ví dụ "trả `SubtaskResult` §3"), **không định nghĩa lại** schema chung.

| | |
|---|---|
| **Chủ UC** | <tên> |
| **Reviewer** | <tên> |
| **Mảng K chính** | Kx, Ky |
| **Trạng thái** | draft · review · approved |

## 1. Mục tiêu (≤ 5 dòng)

Người dùng nào, đưa vào gì, nhận lại gì.

## 2. Phạm vi

- **Trong phạm vi:** …
- **Ngoài phạm vi:** …
- **Phụ thuộc UC khác:** UC-xx cung cấp …; UC này cung cấp cho UC-yy …

## 3. Luồng xử lý

Sơ đồ node (Mermaid), tiếp theo là bảng mô tả từng node.

```mermaid
flowchart LR
  A[node_a] --> B{cond}
  B -->|x| C[node_c]
  B -->|y| D[node_d]
```

| Node | Việc làm | LLM? | Tool / skill | Ra |
|---|---|---|---|---|

**Điều kiện dừng:** …
**Giới hạn:** số vòng tối đa, số lần tự sửa, timeout.

## 4. Schema riêng của UC

Chỉ ghi các schema **chưa có** trong contracts (ví dụ `Invoice`, `LeaveDecision`). Đặt code tại `src/opsagent/<module>/schemas.py`.

## 5. Tool và skill

| Tên | Từ contracts §6 hay mới? | Dùng ở node | Ghi chú |
|---|---|---|---|

Tool mới thì phải thêm vào `contracts.md` qua PR riêng.

## 6. Harness theo mảng K (để chấm U2)

Mỗi mảng K chính viết một đoạn: làm gì để đạt mức **Giỏi** trong rubric mục 4.2, kèm file code tương ứng.

## 7. Tiêu chí chấp nhận → cách đo

| # | Tiêu chí (theo đề tài) | Ngưỡng | Đo bằng (validator / scorer / test) |
|---|---|---|---|

## 8. Eval case

| ID | Tình huống | Tag | Kỳ vọng |
|---|---|---|---|

Tối thiểu 5 case, có ≥ 1 case `edge` và đủ case tối thiểu mà đề tài yêu cầu cho UC.

## 9. Failure mode

| Failure mode | Hậu quả | Cơ chế giảm rủi ro | Kiểm bằng case |
|---|---|---|---|

## 10. Demo

Kịch bản demo trong video (≤ 2 phút): bước nào, trên kênh nào (bot hay web).

## 11. Câu hỏi mở

- …
