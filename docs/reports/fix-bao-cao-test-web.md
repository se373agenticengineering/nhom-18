# Sửa lỗi theo báo cáo test web (22/12/2026)

Tài liệu này tóm tắt các lỗi đã sửa dựa trên "Báo cáo test web Business Ops Agent" (bản `main` tại `06430a7`, #253), nhánh `fix/bao-cao-test-web`. Mỗi lỗi một commit nhỏ, kèm test tái hiện.

## 1. Đã sửa

### Mức cao

| Mã | UC | Lỗi | Cách sửa | File chính |
|---|---|---|---|---|
| C1 | 04 | Đề nghị thanh toán không đối chiếu PO | Bắt buộc có PO tồn tại, đúng nhà cung cấp, đã có phiếu nhập. Tổng đề nghị chờ duyệt và đã duyệt của PO không vượt giá trị PO cộng VAT tối đa 10%. Kiểm trong cùng giao dịch ghi và kiểm lại lúc duyệt. | `mcp/ledger_mcp.py`, `finance/ledger.py` (`po_payment_overrun`), `api/approvals.py` |
| C2 | 03 | Xin nghỉ cho ngày đã qua | Từ chối khi `date_from` nhỏ hơn ngày gửi ("Ngày nghỉ đã qua"). | `hr/agent.py` |
| C3 | 03 | Báo "Đơn chưa gửi" nhưng vẫn có phiếu chờ duyệt | Chỉ tạo phiếu khi khuyến nghị là `recommend_approve`. | `hr/workflow.py` |
| C4 | 03, 01, 06 | Đơn đã duyệt không hiện ở "ai nghỉ" và báo cáo | Khi áp dụng đơn đã duyệt, ghi thêm vào `leave_requests` của `company_db` (`ON CONFLICT DO UPDATE` theo `request_id`, bấm lại không trùng). | `hr/repository.py` (`apply_leave`) |
| C5 | 02 | Sau khi khởi động, trợ lý có thể trộn quy chế cũ và mới | Khoá khi khởi tạo retriever, làm nóng ở luồng nền lúc khởi động (tắt bằng `OPSAGENT_WARMUP_RAG=0`), BM25 dự phòng bỏ tài liệu `superseded` và kiểm câu trả lời bằng `validate_answer`. | `rag/tool.py`, `assistant/sop.py`, `api/app.py` |
| C6 | 04 | Hạn mức duyệt chi lệch quy định | **Nhóm chốt giữ 20 triệu.** Sửa QT-FIN-02 §2.1 trong `data/kb`, README KB và hai eval UC-02 cho khớp; hằng số khai ở một nơi. | `finance/ledger.py`, `data/kb/fin-02-*.md` |
| C7 | 03 | Nghỉ không lương không theo QC-HR-03 §4.2 | Tối đa 10 ngày mỗi năm (`unpaid_max_days_per_year`), phiếu giao cho giám đốc duyệt. | `hr/agent.py`, `hr/repository.py`, `data/hr/policy.json` |

### Mức trung bình

| Mã | Lỗi | Cách sửa |
|---|---|---|
| T1 | Mùa cao điểm vẫn duyệt 2 người nghỉ cùng ngày cùng quán | Lúc duyệt, đếm đơn đã duyệt của quán trong ngày. Có rồi thì từ chối và nêu lý do. Khoảng cao điểm khai ở `peak_seasons` trong `data/hr/policy.json` (mặc định 15/12/2026 đến 14/02/2027, mốc cuối là ước lượng quanh Tết 2027). |
| T2 | Không kiểm thời hạn báo trước | Dưới 5 ngày làm việc vẫn gửi được nhưng kèm cảnh báo "báo trễ" cho quản lý (QC-HR-03 có ngoại lệ nghỉ ốm). |
| T3 | Đổi tài khoản nhà cung cấp do kế toán trưởng duyệt | `resolve_payment_approver(force_director=True)` cho phiếu `supplier_bank_change`. |
| T4 | Đối chiếu hoá đơn không có dung sai | Cho lệch đơn giá tối đa 2% (`PRICE_TOLERANCE`); số lượng hoá đơn chỉ báo khi vượt số thực nhập. |
| T5 | Gõ "Đồng ý" không lưu lịch báo cáo | Nếu lượt trước là `needs_confirmation` và tin nhắn là lời đồng ý hoặc từ chối thì gọi `schedule_service.confirm`. |
| T6 | Duyệt được tổng số hàng vượt tồn kho | Lúc duyệt phiếu chuyển hàng, trừ số đã duyệt chưa giao (`ready`, `handed_over`) khỏi tồn khả dụng, thiếu thì báo ngay cho người duyệt. |
| T7 | Thiếu gói `anthropic` làm hỏng cả nhóm test API | `pytest.importorskip` trong `tests/api/test_llm_startup.py`. Vẫn cần `pip install -e ".[dev,rag]"` trên máy từng người. |
| T8 | Trang Sử dụng LLM luôn bằng 0 | Ghi usage ngay trong `BaseLLMClient.generate` (qua `__init_subclass__`) vào `traces/<ngày>/llm_usage.ndjson`; `/usage` ưu tiên đọc file này, ngày cũ dùng span `agent_loop.step`. Tắt bằng `OPSAGENT_USAGE_LOG=0`. |
| T9 | Web lộ `/docs`, `/redoc`, `/openapi.json`, thiếu header bảo vệ | Tắt ba đường dẫn khi không ở chế độ dev (`OPSAGENT_DEV=1` thì bật); `Caddyfile` thêm HSTS, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, CSP hẹp (`frame-ancestors 'self'`). |
| T10 | Trưởng phòng Sales không lập được báo giá giảm trên 10% | Nếu không còn trưởng phòng Sales khác thì giao giám đốc; giám đốc có quyền duyệt loại phiếu này. |
| T11 | Chi nhánh lan sang vế có khoảng ngày riêng | Sửa quy tắc trong `agents/orchestrator/agent.md` và `router.md`; thêm eval `UC01-056`. **Chưa kiểm bằng LLM thật.** |
| T12 | Email nháp lộ thông tin nội bộ, hẹn hạn đã qua | Hạn ghi dạng "10:30 ngày 29/10/2026", bỏ dòng hồ sơ CRM; khi hạn đã qua thì xin lỗi và hẹn hạn mới (hồ sơ vẫn giữ hạn gốc). |
| T13 | Trả lời quá ít về chuyến hàng | Tóm tắt liệt kê mặt hàng, số lượng, nơi nhận, trạng thái. |

### Mức thấp

| Mã | Cách xử lý |
|---|---|
| N1 | Dịch thông báo lỗi tiếng Anh người dùng đọc (HR, MCP, executor). Test dùng `match=` cũng đổi theo. |
| N2 | Đổi tiêu đề phiếu mẫu thành "Đơn nghỉ phép: ...". |
| N3 | Ghi rõ trong UC-05: bảng chiết khấu 0/5/8/10% là chính sách báo giá sỉ, tách khỏi ưu đãi thẻ thành viên (Kim cương 12%). |
| N5 | Giám đốc đặt lịch dày hơn một lần mỗi giờ được báo "đặt lịch tối thiểu 60 phút" (mã `owner_is_top_approver`). |
| N6 | Server bắt buộc lý do khi từ chối đơn nghỉ. |
| N7 | Cập nhật `docs/use-case.md` (UC làm thêm) và `docs/permissions.md` (vai trò tài xế, bảng phân quyền trang). |

## 2. Không sửa trong code

- **N4:** dữ liệu mặc định chỉ có lịch ca cuối tháng 12 cho vài nhân viên quán Quận 1. Khi demo dùng `python scripts/seed.py --demo`.
- **Deploy (mục 7 của báo cáo):** workflow deploy từ `main` báo lỗi, chưa đụng tới. Cần nhóm quyết định bỏ hoặc sửa.

## 3. Thay đổi hành vi cần biết

1. **Thanh toán:** `create_payment_request` giờ trả lỗi `validation_failed` hoặc `not_found` khi thiếu hoặc sai PO. Mọi nơi gọi phải truyền `po_no` hợp lệ (action `finance.prepare_payment` nhận từ `ref`).
2. **Đơn nghỉ:** `HRWorkflow.review` với `request_approval=True` không còn tạo phiếu cho đơn `recommend_reject` (trạng thái `done`, không có `approval_id`).
3. **Từ chối đơn nghỉ:** gọi `resume(..., "rejected")` phải kèm `note`.
4. **Chính sách HR cũ:** giới hạn nghỉ không lương và mùa cao điểm có mặc định trong code nên DB HR cũ (chưa có khoá mới trong `metadata.policy`) vẫn áp dụng đúng.
5. **Trang Sử dụng LLM:** ngày mới đếm theo từng lời gọi (`llm_usage.ndjson`), nên số lần gọi có thể cao hơn các ngày cũ vốn chỉ đếm bước của `AgentLoop`.

## 4. Kiểm tra trước PR

```bash
python -m ruff check .
python -m ruff format --check .
python scripts/check_skills.py
python scripts/validate_kb.py
python -m evals.run --check
python -m pytest -q
```

Test mới thêm: `tests/actions/test_executor.py` (C1, T13), `tests/test_payment_approval.py` (T3, C1), `tests/test_hr_workflow.py` (C2, C4, C7, T1, T2, N6), `tests/test_work_requests.py` (C2, C3), `tests/rag/test_c5_startup.py` (C5), `tests/test_ledger_reconcile.py` (T4), `tests/test_stock_transfers.py` (T6), `tests/test_usage_report.py` (T8), `tests/api/test_demo_agent_unified.py` (T5), `tests/api/test_uc05_edge_cases.py` (T10), `tests/test_uc11_cs.py` (T12), `tests/api/test_backend_routes.py` (T9).
