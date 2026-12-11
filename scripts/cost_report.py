"""Báo cáo chi phí LLM: ước tính từ trace và đối chiếu với hoá đơn thật.

Cách dùng:
  python scripts/cost_report.py --model qwen3.8-flash --days 2026-12-11
  python scripts/cost_report.py --model qwen3.8-flash --bill-usd 0.42

- Đọc `traces/<ngày>/*.jsonl`, cộng `tokens_in`, `tokens_out` của các span có token.
- Tính chi phí theo bảng giá `DEFAULT_PRICING` (hoặc `LLM_PRICE_*` nếu đặt) cho đúng model.
- Có `--bill-usd`: in chênh lệch so với số tiền trên hoá đơn cloud (lấy từ console).
- Có `--calls-per-day` kèm `--avg-in`/`--avg-out`: dự tính chi phí tháng (30 ngày).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from opsagent.core.llm import calculate_cost  # noqa: E402


def read_usage(trace_dir: Path, day: str | None) -> tuple[int, int, float, int]:
    """Trả về (tokens_in, tokens_out, cost_usd đã ghi trong trace, số span có token)."""
    files = sorted((trace_dir / day).glob("*.jsonl")) if day else sorted(trace_dir.glob("*/*.jsonl"))
    t_in = t_out = spans = 0
    recorded = 0.0
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("tokens_in") is None and rec.get("tokens_out") is None:
                continue
            t_in += rec.get("tokens_in") or 0
            t_out += rec.get("tokens_out") or 0
            recorded += rec.get("cost_usd") or 0.0
            spans += 1
    return t_in, t_out, recorded, spans


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True, help="Tên model để tra giá, ví dụ qwen3.8-flash")
    parser.add_argument("--provider", default=os.getenv("LLM_PROVIDER", "openai"))
    parser.add_argument("--trace-dir", default=str(ROOT / "traces"))
    parser.add_argument("--days", default=None, help="Thư mục ngày trong traces, ví dụ 2026-12-11; bỏ trống = tất cả")
    parser.add_argument("--bill-usd", type=float, default=None, help="Số tiền hoá đơn cloud cùng khoảng thời gian")
    parser.add_argument("--calls-per-day", type=float, default=None)
    parser.add_argument("--avg-in", type=float, default=None, help="Token input trung bình mỗi lần gọi")
    parser.add_argument("--avg-out", type=float, default=None, help="Token output trung bình mỗi lần gọi")
    parser.add_argument("--tokens-in", type=int, default=None, help="Ghi tay token input đã dùng (khi trace không có)")
    parser.add_argument("--tokens-out", type=int, default=None, help="Ghi tay token output đã dùng")
    parser.add_argument("--quota-left", type=int, default=None, help="Quota miễn phí còn lại theo console (token)")
    parser.add_argument("--table-only", action="store_true", help="Bỏ LLM_PRICE_* trong .env, chỉ dùng DEFAULT_PRICING")
    args = parser.parse_args()

    if args.table_only:
        for key in ("LLM_PRICE_IN", "LLM_PRICE_OUT", "LLM_PRICE_CACHED"):
            os.environ.pop(key, None)

    t_in, t_out, recorded, spans = read_usage(Path(args.trace_dir), args.days)
    if args.tokens_in is not None or args.tokens_out is not None:
        t_in = args.tokens_in or 0
        t_out = args.tokens_out or 0
    estimated = calculate_cost(args.model, t_in, t_out, provider=args.provider)

    print(f"Span có token: {spans}" if spans else "Nguồn: nhập tay (--tokens-in/--tokens-out)")
    print(f"Token: input={t_in:,} output={t_out:,}")
    print(f"Ước tính theo bảng giá ({args.model}): ${estimated:.6f}")
    print(f"Ghi trong trace (cost_usd): ${recorded:.6f}")

    if args.quota_left is not None:
        used = t_in + t_out
        billable = max(0, used - max(0, 1_000_000 - args.quota_left))
        share = billable / used if used else 0.0
        billed = calculate_cost(args.model, round(t_in * share), round(t_out * share), provider=args.provider)
        print(f"Quota miễn phí còn: {args.quota_left:,} token (đã dùng {used:,} token)")
        print(f"Phần vượt quota (tính phí): {billable:,} token → ${billed:.8f}")

    if args.bill_usd is not None:
        diff = estimated - args.bill_usd
        pct = (diff / args.bill_usd * 100) if args.bill_usd else float("nan")
        print(f"Hoá đơn cloud: ${args.bill_usd:.6f} → chênh {diff:+.6f} USD ({pct:+.1f}%)")

    if args.calls_per_day and args.avg_in is not None and args.avg_out is not None:
        per_call = calculate_cost(args.model, int(args.avg_in), int(args.avg_out), provider=args.provider)
        monthly = per_call * args.calls_per_day * 30
        print(f"Dự tính: ${per_call:.6f}/lần gọi, ${monthly:.4f}/tháng ({args.calls_per_day:g} lần/ngày)")


if __name__ == "__main__":
    main()
