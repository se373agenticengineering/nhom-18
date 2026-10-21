"""Sinh log giả có đáp án biết trước (dùng cho B1 và B2). Spec: docs/tasks/B2-codemode.md

    python scripts/gen_logs.py --out data/logs --services 5 --lines 20000 --seed 42

Ghi kèm data/logs/_answers.json chứa đáp án đúng cho bộ câu hỏi benchmark.
"""
from __future__ import annotations

import argparse


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/logs")
    ap.add_argument("--services", type=int, default=5)
    ap.add_argument("--lines", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=42)
    ap.parse_args()
    raise NotImplementedError


if __name__ == "__main__":
    main()
