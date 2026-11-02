# Ghi chú thiết kế

> Nơi gom **lý do thiết kế và nguồn tham khảo** của từng thành phần, để cuối kỳ ghép thành báo cáo kỹ thuật và để ôn vấn đáp.
> Code chỉ giữ comment ngắn mô tả hành vi; "vì sao" và "tham khảo từ đâu" ghi ở đây.

## Quy tắc ghi chú

1. **Khi nào ghi:** mỗi PR thêm hoặc đổi một lớp harness (tool, skill, retrieval, memory, state, workflow, verification, permission, logging, human approval, handoff, context) thì thêm / sửa mục tương ứng trong file này ngay trong PR đó.
2. **Mỗi mục một thành phần**, đặt dưới đúng lớp harness ở mục "Theo lớp harness". Dùng đúng khung 6 ý:
   - **Vấn đề:** failure mode cần chặn.
   - **Cách làm:** cơ chế, kèm đường dẫn file và tên hàm / class.
   - **Lý do chọn:** vì sao chọn cách này, phương án đã cân nhắc và bỏ.
   - **Nguồn:** slide buổi mấy, trang mấy; bài báo; tài liệu; dự án tham khảo (Hermes Agent…). Ghi đủ để mục trích dẫn của báo cáo lấy thẳng.
   - **Kiểm chứng:** tên test / eval case chứng minh.
   - **Giới hạn:** điều chưa làm được, rủi ro còn lại.
3. **Ngắn:** mỗi mục ≤ 20 dòng. Chi tiết dài thì link sang `docs/uc/UC-xx.md` hoặc `docs/contracts.md`.
4. **Ghi người viết** ở dòng đầu mỗi mục (`Chủ:` username GitHub) — dùng cho bảng phân công.
5. **Dùng AI:** nếu phần code / thiết kế có AI hỗ trợ, ghi một dòng `AI:` (công cụ, phần việc, đã kiểm chứng thế nào) — gom thành mục minh bạch sử dụng AI.

## Ánh xạ sang báo cáo kỹ thuật

| Mục báo cáo (đề tài §7.2) | Lấy từ |
|---|---|
| Kiến trúc `agent = model + harness`, các lớp harness | Bảng "Theo lớp harness" + ý **Cách làm** |
| Thiết kế từng UC | `docs/uc/UC-xx.md` + các mục ở đây có tag UC |
| Bảng failure mode và cơ chế giảm rủi ro | Ý **Vấn đề** + **Cách làm** + **Kiểm chứng** |
| Giới hạn của giải pháp | Ý **Giới hạn** |
| Tham khảo kiến trúc, trích dẫn | Ý **Nguồn** |
| Minh bạch sử dụng AI | Dòng **AI:** |
| Bảng phân công | Dòng **Chủ:** |

## Theo lớp harness

Mỗi lớp harness một dòng; thêm dòng khi thành phần đầu tiên của lớp đó có code. Mục chi tiết viết bên dưới bảng.

| Lớp | Thành phần | Code | Mục |
|---|---|---|---|
| _(chưa có)_ | | | |

---

<!-- Mẫu một mục: chép khối dưới đây, thay nội dung.

### <Tên thành phần>
Chủ: <username> · <UC liên quan>

- **Vấn đề:**
- **Cách làm:**
- **Lý do chọn:**
- **Nguồn:**
- **Kiểm chứng:**
- **Giới hạn:**
- **AI:** (nếu có)
-->
