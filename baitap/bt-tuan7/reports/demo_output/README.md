# Dữ liệu demo

- `a-live/`: bộ nghiệm thu A mới nhất, Gemini thật + MemoryPlugin upstream, 5 bước đạt; xem summary và pytest.txt.
- `a-attempts/`: diagnostic lượt trước khi hoàn thiện provider transport; không phải lượt đạt.
- `before-memory-merge/`: log runner trước khi plugin được bàn giao; trạng thái skipped cũ được giữ làm lịch sử, không phải trạng thái A hiện tại.

`ui-memory-mock.png` trong reports/ là fixture; các ảnh a-session-* và raw records a-live/ thuộc lượt chạy thật. Key không được lưu cùng dữ liệu.

- `a-direct-runner/`: nghiệm thu bổ sung script Người 2, demo_memory.py chạy trực tiếp qua build_agent, 5 bước Gemini thật; runner exit 0, 68 pytest pass.
