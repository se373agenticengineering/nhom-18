"""So sánh token: native log tools vs Code Mode trên cùng bộ câu hỏi.

    python scripts/bench_codemode.py --logs data/logs --out reports/bench_codemode.md

Mỗi câu hỏi chạy 2 agent mới (NativeLogToolsPlugin / CodeModePlugin), ghi: prompt_tokens tổng,
completion_tokens, số turn, đúng/sai so với _answers.json. Xuất bảng Markdown.
"""
from __future__ import annotations

QUESTIONS = [
    # TODO(người 4): khớp với các khóa trong _answers.json
    "Service nào có nhiều dòng ERROR nhất? Bao nhiêu dòng?",
    "Liệt kê 3 mã lỗi xuất hiện nhiều nhất trên mọi service.",
    "Lần đầu tiên xuất hiện 'connection pool exhausted' là lúc nào, ở service nào?",
    "request_id nào bị timeout ở cả gateway và auth?",
]


def main() -> None:
    raise NotImplementedError


if __name__ == "__main__":
    main()
