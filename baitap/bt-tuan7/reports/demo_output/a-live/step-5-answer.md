Trước đây, dự án sử dụng **JWT** (JSON Web Token).

Lý do chuyển đổi sang **session_cookie** là để **dễ dàng thu hồi (revoke) phiên đăng nhập** so với việc sử dụng JWT (vốn khó thu hồi ngay lập tức nếu chưa hết hạn).