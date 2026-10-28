"""Xem trace theo vòng để debug, và kiểm tra hash chain của audit log.

    python scripts/trace_view.py <run_id> [--root traces]
    python scripts/trace_view.py --verify-audit [--audit audit/audit.jsonl]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opsagent.core.trace import read_trace  # noqa: E402
from opsagent.policy import audit  # noqa: E402


def _short(value, limit: int = 100) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def format_trace(records: list[dict]) -> str:
    """Mỗi span một dòng, thụt lề theo cấp cha-con.

    Nhóm theo vòng: dùng trường `step` do agent loop ghi; trace không có `step` thì mỗi span
    gốc (không có cha) mở một vòng mới.
    """
    has_step = any(r.get("step") is not None for r in records)
    ids = {r["span_id"] for r in records}
    depth: dict[str, int] = {}
    lines: list[str] = []
    turn, last_step = 0, object()
    for r in records:
        parent = r["parent_span_id"]
        d = depth[parent] + 1 if parent in depth else 0
        depth[r["span_id"]] = d
        if has_step:
            step = r.get("step")
            if step is not None and step != last_step:
                last_step = step
                lines.append(f"── vòng {step} " + "─" * 40)
        elif d == 0 and parent not in ids:
            turn += 1
            lines.append(f"── vòng {turn} " + "─" * 40)
        head = f"{'  ' * d}[{r.get('kind')}] {r.get('name')}"
        meta = [f"{r.get('duration_ms', 0)}ms"]
        if r.get("agent"):
            meta.append(f"agent={r['agent']}")
        if r.get("tokens_in") is not None:
            meta.append(f"tok={r['tokens_in']}/{r.get('tokens_out')}")
        if r.get("cost_usd") is not None:
            meta.append(f"${r['cost_usd']}")
        if r.get("stop_reason"):
            meta.append(f"stop={r['stop_reason']}")
        lines.append(f"{head}  ({', '.join(meta)})")
        pad = "  " * d + "    "
        if r.get("input") is not None:
            lines.append(f"{pad}in : {_short(r['input'])}")
        if r.get("output") is not None:
            lines.append(f"{pad}out: {_short(r['output'])}")
    return "\n".join(lines)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # console Windows mặc định cp1252, không in được tiếng Việt
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("run_id", nargs="?", help="run_id cần xem")
    parser.add_argument("--root", help="thư mục traces (mặc định: traces hoặc $OPSAGENT_TRACE_DIR)")
    parser.add_argument("--verify-audit", action="store_true", help="kiểm tra hash chain của audit log")
    parser.add_argument("--audit", help="đường dẫn audit.jsonl (mặc định: audit/audit.jsonl)")
    args = parser.parse_args()

    if args.verify_audit:
        res = audit.verify(args.audit)
        if res.ok:
            print(f"OK: {res.lines} dòng, hash chain nguyên vẹn")
            return 0
        print(f"LỖI tại dòng {res.bad_line}: {res.error}", file=sys.stderr)
        return 1

    if not args.run_id:
        parser.error("cần run_id hoặc --verify-audit")
    records = read_trace(args.run_id, args.root)
    if not records:
        print(f"Không có trace cho run_id={args.run_id}", file=sys.stderr)
        return 1
    print(f"run_id={args.run_id}  {len(records)} span\n")
    print(format_trace(records))
    return 0


if __name__ == "__main__":
    sys.exit(main())
