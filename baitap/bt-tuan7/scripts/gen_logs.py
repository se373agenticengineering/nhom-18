"""Sinh log giả có đáp án biết trước (dùng cho B1 và B2). Spec: docs/tasks/B2-codemode.md

    python scripts/gen_logs.py --out data/logs --services 5 --lines 20000 --seed 42

`--lines` là số dòng nền MỖI service (chia đều cho 3 ngày), chưa tính các dòng của sự cố cài sẵn.
Mặc định 5 x 20000 = 100k dòng (> 50k, đủ lớn để native tool calling tràn context).

Ghi kèm <out>/_answers.json: đáp án đúng cho bộ câu hỏi benchmark, tính LẠI từ chính các dòng đã sinh
(không lấy từ tham số sự cố) nên luôn khớp với dữ liệu.

`--subset` sinh tập NHỎ (~1.7k dòng, SUBSET_LINES dòng nền/service) với `_answers.json` riêng: đủ nhỏ để native tool
calling đọc hết và trả lời được, dùng đo % tiết kiệm token thật (scripts/bench_codemode.py --scope subset).

`--test-log` thêm <out>/../auth.test.log (~7000 dòng, 3 test FAILED) cho B1. File này nằm NGOÀI thư mục log
để không lẫn vào dữ liệu benchmark B2.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

SERVICES = ["gateway", "auth", "orders", "payments", "inventory"]
DAYS = ["2026-10-18", "2026-10-19", "2026-10-20"]
INCIDENT_DAY = DAYS[1]
INCIDENT_SERVICE = "payments"
POOL_MSG = "connection pool exhausted"

LINE_RE = re.compile(
    r'^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z) (?P<level>INFO|WARN|ERROR) (?P<service>[a-z]+) '
    r'request_id=(?P<request_id>req-[0-9a-f]{8}) code=(?P<code>E\d{4}|-) msg="(?P<msg>[^"]*)" '
    r'latency_ms=(?P<latency_ms>\d+)$'
)

# (code, msg, trọng số) cho từng service. INFO không có mã lỗi (code=-).
INFO_MSGS = {
    "gateway": ["GET /api/orders 200", "POST /api/login 200", "GET /api/products 200", "POST /api/checkout 200",
                "GET /healthz 200", "route resolved"],
    "auth": ["login ok", "token issued", "token verified", "session created", "password hash verified"],
    "orders": ["order created", "order updated", "order fetched", "cart merged", "order confirmed"],
    "payments": ["charge succeeded", "refund issued", "payment method validated", "invoice generated"],
    "inventory": ["stock reserved", "stock released", "sku lookup", "stock level fetched"],
}
WARN_MSGS = {
    "gateway": [("E5002", "rate limited client", 5), ("E5004", "slow upstream response", 5)],
    "auth": [("E2003", "suspicious login attempt", 4), ("E2004", "token near expiry", 6)],
    "orders": [("E4003", "retrying order write", 5), ("E4004", "slow query", 4)],
    "payments": [("E3003", "3ds challenge required", 5), ("E3004", "slow bank response", 4)],
    "inventory": [("E6003", "low stock", 6), ("E6004", "cache miss storm", 3)],
}
ERROR_MSGS = {
    "gateway": [("E5001", "upstream timeout", 40), ("E5003", "bad gateway", 18), ("E5005", "tls handshake failed", 4)],
    "auth": [("E1001", "db timeout", 20), ("E2002", "token expired", 40), ("E2001", "token invalid", 10)],
    "orders": [("E1001", "db timeout", 18), ("E4001", "order validation failed", 14), ("E4002", "write conflict", 8)],
    "payments": [("E3001", "payment declined", 30), ("E3002", "payment provider 502", 14), ("E1001", "db timeout", 6)],
    "inventory": [("E6001", "out of stock", 22), ("E6002", "inventory sync failed", 8), ("E1001", "db timeout", 6)],
}
POOL_CODE = "E1003"

SUBSET_LINES = 330   # với seed 42 cho đáp án duy nhất (mã hạng 3 > hạng 4); đổi thì chạy lại test
SUBSET_SEED = 42

# Ba mã lỗi phải áp đảo mã thứ 4 (kiểm trong _compute_answers).
TOP_CODES_N = 3


def _fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _day_start(day: str) -> datetime:
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)


class _Gen:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.used_ids: set[str] = set()
        self.rows: list[tuple[str, str, str]] = []  # (service, day, line); ts là tiền tố nên sort theo chuỗi

    def req_id(self) -> str:
        while True:
            rid = f"req-{self.rng.getrandbits(32):08x}"
            if rid not in self.used_ids:
                self.used_ids.add(rid)
                return rid

    def add(self, service: str, dt: datetime, level: str, code: str, msg: str, latency: int,
            rid: str | None = None) -> None:
        line = (f'{_fmt_ts(dt)} {level} {service} request_id={rid or self.req_id()} code={code} '
                f'msg="{msg}" latency_ms={latency}')
        self.rows.append((service, dt.strftime("%Y-%m-%d"), line))

    def rand_time(self, day: str) -> datetime:
        return _day_start(day) + timedelta(milliseconds=self.rng.randrange(86_400_000))

    def weighted(self, table: list[tuple[str, str, int]]) -> tuple[str, str]:
        code, msg, _ = self.rng.choices(table, weights=[w for _, _, w in table])[0]
        return code, msg

    def latency(self, level: str, msg: str) -> int:
        if "timeout" in msg:
            return self.rng.choice([5000, 10000, 30000])
        base = {"INFO": 40, "WARN": 400, "ERROR": 250}[level]
        return int(self.rng.expovariate(1 / base)) + 5

    def background(self, service: str, day: str, n: int) -> None:
        for _ in range(n):
            dt = self.rand_time(day)
            r = self.rng.random()
            if r < 0.02:
                level, (code, msg) = "ERROR", self.weighted(ERROR_MSGS[service])
            elif r < 0.07:
                level, (code, msg) = "WARN", self.weighted(WARN_MSGS[service])
            else:
                level, code, msg = "INFO", "-", self.rng.choice(INFO_MSGS[service])
            self.add(service, dt, level, code, msg, self.latency(level, msg))

    def plant_incidents(self, lines_per_service: int) -> None:
        rng = self.rng
        # 1) connection pool exhausted: bắt đầu ở một thời điểm cụ thể trên payments, kéo dài 45 phút.
        t0 = _day_start(INCIDENT_DAY) + timedelta(hours=rng.randint(13, 16), minutes=rng.randint(0, 59),
                                                  seconds=rng.randint(0, 59), milliseconds=rng.randint(0, 999))
        burst = max(60, int(lines_per_service * 0.08))
        offsets = sorted(rng.randrange(45 * 60 * 1000) for _ in range(burst))
        offsets[0] = 0  # mốc bắt đầu chính xác = t0
        for off in offsets:
            dt = t0 + timedelta(milliseconds=off)
            if rng.random() < 0.85:
                self.add(INCIDENT_SERVICE, dt, "ERROR", POOL_CODE, POOL_MSG, rng.randint(2000, 9000))
            else:
                code, msg = self.weighted(ERROR_MSGS[INCIDENT_SERVICE])
                self.add(INCIDENT_SERVICE, dt, "ERROR", code, msg, self.latency("ERROR", msg))
        # Hệ quả lan sang orders (SAU t0, nên "lần đầu tiên" vẫn là payments).
        for _ in range(max(5, burst // 10)):
            dt = t0 + timedelta(seconds=rng.randint(60, 40 * 60), milliseconds=rng.randint(0, 999))
            self.add("orders", dt, "ERROR", "E4005", f"payments client: {POOL_MSG}", rng.randint(1000, 4000))

        # 2) request_id timeout ở CẢ gateway và auth (cài sẵn 4 id).
        for _ in range(4):
            rid = self.req_id()
            dt = self.rand_time(rng.choice(DAYS))
            self.add("gateway", dt, "ERROR", "E5001", "upstream timeout", 30000, rid)
            self.add("auth", dt + timedelta(milliseconds=rng.randint(10, 900)), "ERROR", "E1001", "db timeout",
                     10000, rid)
        # Mồi nhử: id chỉ xuất hiện ở một phía / xuất hiện ở cả hai nhưng không timeout.
        for _ in range(max(10, lines_per_service // 200)):
            rid = self.req_id()
            dt = self.rand_time(rng.choice(DAYS))
            self.add("gateway", dt, "INFO", "-", "POST /api/login 200", self.latency("INFO", ""), rid)
            self.add("auth", dt + timedelta(milliseconds=rng.randint(5, 300)), "INFO", "-", "login ok",
                     self.latency("INFO", ""), rid)

    def write(self, out: Path) -> int:
        buckets: dict[tuple[str, str], list[str]] = {}
        for service, day, line in self.rows:
            buckets.setdefault((service, day), []).append(line)
        for (service, day), lines in buckets.items():
            lines.sort()  # ts cố định độ dài ở đầu dòng; sort ổn định giữ thứ tự sinh khi trùng ms
            d = out / service
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{day}.log").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        return len(self.rows)


def parse_line(line: str) -> dict | None:
    m = LINE_RE.match(line.rstrip("\n"))
    return m.groupdict() if m else None


def compute_answers(log_dir: Path) -> dict:
    """Tính đáp án bằng cách đọc lại file log (độc lập với bước sinh)."""
    err_by_service: Counter[str] = Counter()
    err_codes: Counter[str] = Counter()
    timeouts: dict[str, set[str]] = {"gateway": set(), "auth": set()}
    first_pool: tuple[str, str] | None = None  # (ts, service)
    for f in sorted(log_dir.glob("*/*.log")):
        for line in f.read_text(encoding="utf-8").splitlines():
            row = parse_line(line)
            if row is None:
                raise ValueError(f"dòng không đúng format trong {f}: {line!r}")
            if row["level"] == "ERROR":
                err_by_service[row["service"]] += 1
                err_codes[row["code"]] += 1
            if "timeout" in row["msg"] and row["service"] in timeouts:
                timeouts[row["service"]].add(row["request_id"])
            if POOL_MSG in row["msg"] and (first_pool is None or row["ts"] < first_pool[0]):
                first_pool = (row["ts"], row["service"])
    top_service, top_count = err_by_service.most_common(1)[0]
    ranked = err_codes.most_common(TOP_CODES_N + 1)
    if len(ranked) > TOP_CODES_N and ranked[TOP_CODES_N - 1][1] == ranked[TOP_CODES_N][1]:
        raise ValueError("mã lỗi hạng 3 và hạng 4 bằng nhau; đáp án không duy nhất, hãy đổi --seed/--lines")
    runner_up = err_by_service.most_common(2)[1][1]
    if runner_up == top_count:
        raise ValueError("hai service có số ERROR bằng nhau; đáp án không duy nhất")
    assert first_pool is not None
    return {
        "top_error_service": {"service": top_service, "count": top_count},
        "top_error_codes": {"codes": [c for c, _ in ranked[:TOP_CODES_N]],
                            "counts": {c: n for c, n in ranked[:TOP_CODES_N]}},
        "pool_exhausted_first": {"timestamp": first_pool[0], "service": first_pool[1]},
        "timeout_gateway_and_auth": {"request_ids": sorted(timeouts["gateway"] & timeouts["auth"])},
    }


def gen_test_log(path: Path, seed: int, n_lines: int = 7000) -> list[str]:
    """auth.test.log kiểu pytest -v với đúng 3 test FAILED; trả tên 3 test lỗi."""
    rng = random.Random(seed + 1)
    failed = ["tests/test_auth.py::test_refresh_token_race", "tests/test_auth.py::test_session_cookie_expiry",
              "tests/test_auth.py::test_concurrent_login_lock"]
    names = [f"tests/test_auth.py::test_case_{i:04d}" for i in range(n_lines - 60)]
    passed_lines = [f"{n} PASSED [{(i * 100) // len(names):3d}%]" for i, n in enumerate(names)]
    for t in failed:
        passed_lines.insert(rng.randrange(len(passed_lines)), f"{t} FAILED")
    out = ["============================= test session starts =============================",
           "platform linux -- Python 3.13.5, pytest-8.3.2", f"collected {len(names) + 3} items", ""]
    out += passed_lines
    out += ["", "================================== FAILURES ==================================="]
    details = {
        failed[0]: ("AssertionError: assert 2 == 1", "src/session.py:88: concurrent refresh issued two tokens"),
        failed[1]: ("AssertionError: cookie still valid after max_age",
                    "src/auth.py:142: expiry computed from issue time, not last use"),
        failed[2]: ("TimeoutError: lock not released after 5.0s", "src/auth.py:201: lock held across await"),
    }
    for t in failed:
        err, loc = details[t]
        out += [f"_____ {t.split('::')[1]} _____", "", "    def body():", f"E   {err}", f"{loc}", ""]
    out += ["=========================== short test summary info ==========================="]
    out += [f"FAILED {t} - {details[t][0]}" for t in failed]
    out += [f"======================= 3 failed, {len(names)} passed in 41.20s ======================="]
    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    return failed


def generate(out: Path, services: int = 5, lines: int = 20000, seed: int = 42, test_log: bool = False) -> dict:
    if not 1 <= services <= len(SERVICES):
        raise ValueError(f"--services phải trong 1..{len(SERVICES)}")
    chosen = SERVICES[:services]
    if not {"gateway", "auth", "payments", "orders"} <= set(chosen):
        raise ValueError("cần ít nhất 4 service (gateway, auth, orders, payments) để có đủ sự cố cài sẵn")
    g = _Gen(seed)
    per_day = lines // len(DAYS)
    for s in chosen:
        for day in DAYS:
            g.background(s, day, per_day)
    g.plant_incidents(lines)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*/*.log"):  # sinh lại sạch, tránh sót file của lần chạy trước
        old.unlink()
    total = g.write(out)
    answers = compute_answers(out)
    answers["_meta"] = {"seed": seed, "services": chosen, "lines_per_service": lines, "total_lines": total}
    if test_log:
        answers["test_log"] = {"failed": gen_test_log(out.parent / "auth.test.log", seed)}
    (out / "_answers.json").write_text(json.dumps(answers, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8", newline="\n")
    return answers


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/logs")
    ap.add_argument("--services", type=int, default=5)
    ap.add_argument("--lines", type=int, default=20000, help="số dòng nền mỗi service (chia đều 3 ngày)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--subset", action="store_true",
                    help=f"tập nhỏ: --lines {SUBSET_LINES} --seed {SUBSET_SEED}; --out mặc định data/logs_small")
    ap.add_argument("--test-log", action="store_true", help="sinh thêm <out>/../auth.test.log cho B1")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # console Windows mặc định cp1252
    if a.subset:
        a.lines, a.seed = SUBSET_LINES, SUBSET_SEED
        if a.out == "data/logs":
            a.out = "data/logs_small"
    ans = generate(Path(a.out), a.services, a.lines, a.seed, a.test_log)
    print(f"Đã sinh {ans['_meta']['total_lines']} dòng vào {a.out} (seed={a.seed})")
    print(json.dumps({k: v for k, v in ans.items() if not k.startswith('_')}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
