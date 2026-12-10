# Kịch bản video demo cuối kỳ (#85)

Tổng thời lượng tối đa 15 phút. Mỗi UC tối đa 2 phút, theo mục **10. Demo** trong spec của UC đó; chủ UC tự quay
phần của mình, người dựng ghép theo thứ tự dưới đây. Mọi dữ liệu, nhân viên, hoá đơn và mã demo trong video là hư cấu.

## 1. Thứ tự và thời lượng

| # | Phần | Người quay | Thời lượng | Mốc | Nguồn kịch bản |
|---|---|---|---|---|---|
| 0 | Mở đầu: bài toán, đội agent | CallMeeTiiu | 1:00 | 0:00 | mục 2 dưới đây |
| 1 | Kiến trúc và harness | CallMeeTiiu | 1:30 | 1:00 | mục 3 dưới đây |
| 2 | UC-01 Orchestrator định tuyến và tách việc | CallMeeTiiu | 2:00 | 2:30 | `docs/uc/UC-01.md` §10 |
| 3 | UC-02 Hỏi đáp quy định có trích dẫn | phuocthuan123vt | 2:00 | 4:30 | `docs/uc/UC-02-demo.md` |
| 4 | UC-03 Đơn nghỉ phép và chấm công | truongto1110 | 2:00 | 6:30 | `docs/uc/UC-03.md` §10, `docs/uc03-demo.md` |
| 5 | UC-04 Hoá đơn, đối chiếu 3 bên, lệnh chi chờ duyệt | huynhhoangtuvan-ops | 2:00 | 8:30 | `docs/uc/UC-04.md` §10 |
| 6 | UC-06 Báo cáo định kỳ nhiều phòng ban | ngocxuyen0629 | 2:00 | 10:30 | `docs/uc/UC-06.md` §10 |
| 7 | UC-09 Phân quyền, chống giả mạo, audit | CallMeeTiiu | 1:30 | 12:30 | `docs/uc/UC-09.md` §10 |
| 8 | Eval, giới hạn và kết | phuocthuan123vt | 1:00 | 14:00 | mục 4 dưới đây |
| | **Tổng** | | **15:00** | | |

Không quay phần chưa merge vào `main`.

## 1a. Màn hình dùng cho từng phần

Hai app web chạy song song trên máy quay, cả hai chỉ nghe `127.0.0.1`:

- App demo chính (`python -m uvicorn opsagent.api.app:app --port 8000`): `/` (đơn nghỉ phép UC-03), `/jobs` (job định kỳ
  UC-06), `/agents` (sơ đồ đội agent), `/evals` (dashboard eval), `/audit` (tra cứu audit log và trace, sau khi #160 merge).
- Trang chat nối agent thật (`python scripts/seed.py` rồi `python -m opsagent.api.demo_agent`, cổng 8001, theo #181): gửi yêu cầu, theo dõi run, hàng đợi phê duyệt;
  `/monitor` để xem từng bước của một run.

| # | Phần | Màn hình |
|---|---|---|
| 0 | Mở đầu | `/agents` (cổng 8000) |
| 1 | Kiến trúc và harness | Sơ đồ kiến trúc trong slide, `/monitor` (cổng 8001) |
| 2 | UC-01 | Trang chat (cổng 8001), `/monitor` |
| 3 | UC-02 | Terminal `python scripts/uc02_demo.py --step N`, sau đó `/audit` mở trace |
| 4 | UC-03 | `/` (cổng 8000) với mã đăng nhập demo, theo `docs/uc03-demo.md` |
| 5 | UC-04 | Trang chat (cổng 8001), hàng đợi phê duyệt trên web hoặc Telegram |
| 6 | UC-06 | Trang chat (cổng 8001) hoặc Telegram để tạo lịch, `/jobs` (cổng 8000) |
| 7 | UC-09 | Telegram (tài khoản nhân viên kho), trang chat với tài khoản giám đốc, `/audit` |
| 8 | Eval và kết | `/evals` (cổng 8000) |

Trang chat cho UC-01, UC-04, UC-06 dùng được sau khi PR trang chat của CallMeeTiiu merge; cập nhật lệnh chạy ở đây nếu
PR đó đổi cổng hay đường dẫn.

## 2. Mở đầu (0:00–1:00)

- Cà phê Gỗ Mộc (hư cấu): chuỗi quán có các phòng Vận hành, Nhân sự, Kế toán, Kinh doanh. Nhân viên làm việc qua Telegram và web.
- Một orchestrator nhận yêu cầu, giao việc cho agent của từng phòng; mỗi agent chỉ dùng tool trong allowlist của mình.
- Mở màn hình `/agents` (sơ đồ đội agent) để người xem thấy orchestrator và các agent phòng ban.
- Nêu 6 UC sẽ demo và nguyên tắc chung: việc ghi hoặc chi tiền luôn qua phiếu chờ duyệt, quyền kiểm bằng danh tính người gửi.

## 3. Kiến trúc và harness (1:00–2:30)

- Sơ đồ: kênh (Telegram, web) → gateway gắn `Identity` → orchestrator (LangGraph) → agent phòng ban → tool qua MCP.
- Agent loop có 5 điều kiện dừng và bàn giao cho người khi không chắc.
- Kiểm quyền 2 tầng (lúc giao việc và trước mỗi tool call), audit log nối chuỗi hash.
- Mỗi run có trace JSONL; mở nhanh màn hình `/monitor` (theo dõi run trực tiếp) để giới thiệu, phần UC-01 sẽ dùng lại.
- Eval runner chung `python -m evals.run --all` chạy case của mọi UC.

## 4. Eval, giới hạn và kết (14:00–15:00)

- Mở dashboard eval (`/evals`): tỉ lệ đạt theo UC của lần chạy mới nhất, so với lần baseline.
- Đọc số từ lần chạy eval mới nhất, không đọc số chép sẵn trong tài liệu.
- Nêu giới hạn chung: dữ liệu hư cấu và bộ case nhỏ do nhóm tự viết; LLM là Gemma 4 26B do UIT cung cấp, chỉ gọi được khi bật VPN của trường nên tốc độ phụ thuộc mạng lúc quay; chưa có xác thực production.
- Kết: link repo, tag `v1.0`, tài liệu phân công và minh bạch AI (`docs/team-and-ai.md`).

## 5. Quy định khi quay

- Chỉ quay từ code đã merge vào `main` tại tag `v1.0`; ghi commit hash ở cuối video hoặc trong mô tả.
- Bật VPN của UIT và chạy thử một yêu cầu trước khi quay để chắc LLM (Gemma 4 26B) đang trả lời.
- Chạy lại `python scripts/seed.py` trước khi quay: #181 đổi số tài khoản nhà cung cấp trong dữ liệu mẫu cho khớp hoá đơn, DB cũ sẽ làm UC-04 lệch.
- Không để lộ `.env`, key, token hay đường dẫn chứa tên máy; đóng các tab không liên quan.
- Phông terminal và trình duyệt đủ lớn để đọc (terminal ≥ 16pt, trình duyệt zoom 125%).
- Không cắt ghép làm thay đổi kết quả; được cắt khoảng chờ LLM, và chèn chú thích "đã cắt thời gian chờ".
- Mỗi phần mở đầu bằng một câu nói rõ UC và người trình bày, kết thúc trước giới hạn thời gian của phần đó.
- Xuất file MP4 1080p, giữ nguyên âm thanh; ghép xong kiểm tổng thời lượng ≤ 15:00.

## 6. Checklist trước khi nộp

- [ ] Mỗi chủ UC đã quay và gửi file phần của mình
- [ ] Đã gắn tag `v1.0` cho commit dùng để quay
- [ ] Video ghép xong, tổng ≤ 15:00
- [ ] Link video đã thêm vào README (tiêu chí nghiệm thu của #85)
