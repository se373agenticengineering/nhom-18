"""Khoá các điểm an toàn của chuông thông báo trong web/app.js (kiểm tĩnh; hành vi đã bấm thử trên trình duyệt)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = (ROOT / "web/app.js").read_text(encoding="utf-8")
CSS = (ROOT / "web/app.css").read_text(encoding="utf-8")


def bell_source():
    start = JS.index("function notificationBell()")
    return JS[start : JS.index("function mount(opts)", start)]


def test_bell_is_for_every_role_and_has_no_innerhtml():
    assert "const bell = notificationBell();" in JS
    assert "innerHTML" not in bell_source()
    assert "insertAdjacentHTML" not in bell_source()


def test_bell_keyboard_and_refresh_rules():
    src = bell_source()
    assert 'e.key === "Escape"' in src and "focusout" in src
    assert "if (busy) return;" in src  # không có hai request làm mới cùng lúc
    assert 'document.visibilityState === "visible"' in src and "30000" in src
    assert "started === epoch" in src  # kết quả làm mới cũ không ghi đè "đánh dấu tất cả"
    assert "focusedId" in src  # dựng lại danh sách vẫn giữ focus


def test_bell_css_has_phone_layout():
    assert ".ws-notif-row" in CSS and "position: fixed;" in CSS.split(".ws-notif {", 2)[-1]
