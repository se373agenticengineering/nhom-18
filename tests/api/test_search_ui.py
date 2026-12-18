"""Khoá các điểm an toàn của bảng lệnh Ctrl+K và khối lịch sử (kiểm tĩnh; hành vi đã bấm thử trên trình duyệt)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = (ROOT / "web/app.js").read_text(encoding="utf-8")


def block(start, end):
    a = JS.index(start)
    return JS[a : JS.index(end, a)]


def test_palette_debounces_and_drops_stale_responses():
    src = block("const palette = {", "// ----------------------------------------------------------------")
    assert "setTimeout(() => remoteSearch(q, mine), 250)" in src
    assert "const mine = ++seq;" in src and "if (mine !== seq) return;" in src
    assert "q.length >= 2" in src
    assert "/api/search?q=" in src and "innerHTML" not in src


def test_history_toggle_uses_text_content_only():
    src = block("function historyToggle(", "// ----------------------------------------------------------------")
    assert "/api/history/" in src and "innerHTML" not in src
    for page in ("approvals", "requests"):
        html = (ROOT / f"web/{page}.html").read_text(encoding="utf-8")
        assert "ws.historyToggle(" in html and "innerHTML" not in html
