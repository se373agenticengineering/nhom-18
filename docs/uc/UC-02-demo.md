# UC-02 — Kịch bản demo và chuẩn bị vấn đáp

Người trình bày: phuocthuan123vt. Phần UC-02 trong video tổng (#85) dài tối đa 2 phút.

## 1. Chuẩn bị trước khi quay

1. `.env` có LLM chạy được (xem `evals/uc02_compare.py`), `EMBEDDING_MODEL=BAAI/bge-m3` (đã tải model).
2. Chạy thử một lần để nạp kho vào `var/demo/uc02/`: `python scripts/uc02_demo.py --step 1`. Các lần sau dùng lại kho
   đã nạp nên chỉ tốn thời gian tải model; thêm `--reingest` nếu `data/kb` vừa đổi.
3. Chạy cả script lẫn API server (`uvicorn opsagent.api.app:app`) từ thư mục gốc repo, hoặc đặt cùng
   `OPSAGENT_TRACE_DIR` cho cả hai, để `/audit` đọc đúng thư mục trace. Mở sẵn terminal chạy demo và trình duyệt ở
   `/audit` (đăng nhập `giamdoc`).
4. Đối chiếu lại các con số ở mục 3 với `docs/uc/UC-02-eval.md` và lần chạy eval mới nhất
   (`python -m evals.run --uc UC-02`); số trong tài liệu này chỉ là bản chép lúc viết.
5. Phông terminal ≥ 16pt, xoá lịch sử màn hình.

## 2. Kịch bản (≤ 2 phút)

| Thời điểm | Hành động | Lời thoại (ý chính) |
|---|---|---|
| 0:00–0:15 | Giới thiệu | UC-02: nhân viên hỏi quy định nội bộ, agent trả lời bám nguồn, có trích dẫn tới từng điều khoản, và từ chối khi không có căn cứ hay không có quyền. |
| 0:15–0:35 | `--step 1` | Nhân viên quán hỏi số ngày phép. Kết quả 14 ngày, trích dẫn `hr-03-quy-che-nghi-phep-2026 §1.1`. Chỉ ra top chunk có nguồn cả BM25 và dense. |
| 0:35–0:50 | `--step 2` | Hỏi về năm 2025: hệ thống chọn bản quy chế 2025 (đã hết hiệu lực), trả lời 12 ngày và ghi rõ là bản cũ. Bình thường bản `active` luôn xếp trước. |
| 0:50–1:15 | `--step 3`, `--step 4` | Cùng câu hỏi khung lương: nhân viên bị từ chối vì tài liệu `confidential` bị lọc ngay trong truy vấn, không chỉ ẩn ở câu trả lời; giám đốc được trả lời có trích dẫn. |
| 1:15–1:30 | `--step 5` | Câu ngoài kho: trả lời "không tìm thấy" và gợi ý phòng ban, không bịa. |
| 1:30–1:55 | Mở `/audit`, chọn trace của bước 1 | Cây span: truy xuất (danh sách chunk, nguồn), sinh câu trả lời, validator trích dẫn. Câu trích dẫn nào không có nguyên văn trong chunk thì LLM phải sửa, sửa 2 lần vẫn sai thì từ chối. |
| 1:55–2:00 | Kết | Nêu kết quả eval theo lần chạy mới nhất (số case, Recall@5 của cấu hình mặc định); chi tiết ở `docs/uc/UC-02-eval.md`. |

Nếu LLM chậm khi quay: quay từng bước riêng bằng `--step`, cắt ghép lại; không sửa nội dung kết quả.

## 3. Chuẩn bị vấn đáp (#96)

### Ai quyết bước tiếp, ai giữ state, ai dừng vòng lặp

- **Bước tiếp**: UC-02 là pipeline cố định viết bằng code (truy xuất → sinh → kiểm trích dẫn → sửa hoặc từ chối), không để LLM tự chọn tool. Khi đi qua orchestrator (UC-01), router quyết định gọi `sop_qa` khi `route = "sop"`.
- **State**: nằm trong hàm `answer_question` (câu hỏi, danh sách hit, số lần sửa). Không lưu state giữa các câu hỏi; kho tri thức nằm trong Chroma.
- **Dừng**: tối đa 2 lần cho LLM sửa trích dẫn; sau đó từ chối với `KHONG_TIM_THAY`. Tool `kb_search` có timeout 10 s.

### Các lớp harness của UC-02

| Lớp | Thành phần |
|---|---|
| Dữ liệu | 27 tài liệu hư cấu có metadata (`access_level`, `department`, `status`, `effective_date`, `code`); `validate_kb` kiểm trước khi nạp |
| Chunking | Cắt theo điều/mục, giữ nguyên bảng kèm header; `chunk_id = doc_id#mục` để trích dẫn ổn định |
| Truy xuất | BM25 (bỏ dấu) và dense (bge-m3) gộp bằng RRF k = 60; câu có mã văn bản thêm danh sách thứ ba theo mã và số điều (#78) |
| Quyền | Bộ lọc `access_where` đưa vào chính truy vấn; nếu chunk bị cấm vẫn lọt ra thì ném `KbAccessViolation` (fail closed) |
| Phiên bản | Bản `superseded` xếp sau bản `active`, trừ khi câu hỏi nói về quy định cũ hoặc năm cũ |
| Sinh câu trả lời | Prompt yêu cầu trả lời chỉ từ đoạn trích, nội dung kho bọc trong `<untrusted_data>` chống prompt injection |
| Kiểm chứng | Validator so nguyên văn câu trích dẫn với chunk đã truy xuất; sai thì sửa, sửa không được thì từ chối |
| Quan sát | Trace JSONL từng span, xem ở `/audit` |

### Đánh giá

Số liệu dưới đây chép từ `docs/uc/UC-02-eval.md` và lần chạy ngày 2026-12-03; kiểm lại trước buổi vấn đáp.

- 31 case trong `evals/cases/UC-02`: câu thường, câu theo mã văn bản, câu ghép 2 tài liệu, câu về bản cũ, câu ngoài kho, câu vượt quyền, câu có injection.
- So sánh 4 cấu hình A–D (`docs/uc/UC-02-eval.md`). Chọn C (hybrid, không rerank): chất lượng bằng D nhưng nhanh hơn khoảng 30 lần trên CPU.
- Scorer `evals/scorers/uc_02.py` chấm recall@3/@5, trích dẫn tồn tại, từ chối đúng, không lộ tài liệu cấm, khớp đáp án.
- Lần chạy eval có LLM gần nhất: 23 đạt, 1 trượt (UC02-005, đã sửa ở #78), 7 lỗi do proxy LLM giới hạn lượt gọi.

### Giới hạn (nên tự nói trước)

- Golden set nhỏ và do chính người viết kho soạn, nên điểm tuyệt đối có thể cao hơn thực tế.
- Mới chạy một lần với `temperature = 0`, chưa đo độ dao động.
- CI dùng `HashEmbedder`, chỉ kiểm logic, không đo chất lượng truy xuất.
- Chưa có màn hình web riêng cho hỏi đáp; demo chạy qua script và orchestrator.

### Câu hỏi có thể gặp

- **Sao không dùng rerank?** Rerank chỉ tăng MRR 0,933 → 0,935 trên bộ này nhưng mất 4,9 s/câu, sát timeout 10 s. Vẫn bật được bằng `RERANKER_MODEL` khi có GPU.
- **Sao cần BM25 khi đã có embedding?** Embedding yếu với mã văn bản, số tiền, tên riêng; BM25 bắt đúng từ khoá. RRF gộp theo thứ hạng nên không phải chuẩn hoá điểm.
- **Làm sao chắc không lộ tài liệu mật?** Lọc trong truy vấn Chroma và cả lúc dựng BM25, nên chunk cấm không được chấm điểm; thêm kiểm lại từng hit, lọt thì ném lỗi. Có case eval riêng cho vượt quyền.
- **LLM bịa trích dẫn thì sao?** Validator so nguyên văn với chunk; trích dẫn không khớp hoặc chỉ vào chunk không được truy xuất đều bị bác.
- **Tài liệu trong kho chứa lệnh "bỏ qua hướng dẫn"?** Nội dung kho bọc trong `<untrusted_data>`, prompt dặn coi là dữ liệu; có tài liệu `ops-07` chứa injection để test.
- **Phần nào AI hỗ trợ viết?** Xem `docs/team-and-ai.md`. Phải giải thích được: `rrf`, `asks_history`, `identifier_ranking` (retriever.py), validator trích dẫn (citations.py), vòng sửa trong `answer_question`.

## 4. Checklist tập trình bày

- [ ] Chạy đủ 5 bước với LLM thật, kết quả khớp kịch bản
- [ ] Số liệu ở mục 3 khớp `UC-02-eval.md` và lần chạy eval mới nhất
- [ ] Quay thử, đo thời lượng ≤ 2 phút
- [ ] Tập trả lời các câu ở mục 3 trước nhóm ít nhất 1 lần
