import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from evals import run as runner
from evals.cases import load_cases, validate_case

ROOT = Path(__file__).resolve().parents[1]


def make_case(n=1, uc="UC-03", **over):
    case = {
        "id": f"UC{uc[-2:]}-{n:03d}",
        "uc": uc,
        "title": f"case {n}",
        "tags": ["happy"],
        "identity": {"user_id": "emp_005", "department": "hr", "role": "staff"},
        "seed": "default",
        "input": {"message": "xin nghỉ phép 2 ngày"},
        "expected": {"decision": "approve"},
        "metrics": ["decision_match"],
    }
    case.update(over)
    return case


def write_cases(root, uc="UC-03", n=3, **over):
    d = root / uc
    d.mkdir(parents=True, exist_ok=True)
    for i in range(1, n + 1):
        (d / f"{uc[-2:]}-{i:03d}.yaml").write_text(
            yaml.safe_dump(make_case(i, uc, **over), allow_unicode=True),
            encoding="utf-8",
        )
    return root


def passing(case):
    return {
        "passed": True,
        "scores": {"decision_match": 1.0},
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": 0.001,
        "trace_path": f"traces/{case['id']}.jsonl",
    }


def failing(case):
    return {"passed": False, "scores": {"decision_match": 0.0}}


# ---- schema ----


def test_case_hop_le():
    assert validate_case(make_case(), "UC-03") == []


@pytest.mark.parametrize(
    ("over", "expect"),
    [
        ({"id": "x"}, "`id` phải dạng"),
        ({"id": "UC01-001"}, "không thuộc thư mục"),
        ({"uc": "UC-01"}, "phải trùng tên thư mục"),
        ({"tags": ["lạ"]}, "giá trị lạ"),
        ({"tags": []}, "`tags`"),
        ({"identity": {"user_id": "e"}}, "thiếu `department`"),
        ({"input": {"message": "a", "file": "b"}}, "đúng một trong"),
        ({"input": {}}, "đúng một trong"),
        ({"expected": {}}, "`expected`"),
        ({"metrics": []}, "`metrics`"),
        ({"seed": ""}, "`seed`"),
    ],
)
def test_case_sai(over, expect):
    errors = validate_case(make_case(**over), "UC-03")
    assert any(expect in e for e in errors), errors


def test_thieu_truong():
    case = make_case()
    del case["metrics"], case["expected"]
    assert validate_case(case, "UC-03") == [
        "thiếu trường `expected`",
        "thiếu trường `metrics`",
    ]


def test_load_loc_theo_uc_va_tag_va_bao_loi_file_hong(tmp_path):
    write_cases(tmp_path, "UC-03", 3)
    write_cases(tmp_path, "UC-01", 2, tags=["attack"])
    (tmp_path / "UC-03" / "hong.yaml").write_text("id: [oops", encoding="utf-8")
    (tmp_path / "UC-03" / "thieu.yaml").write_text("id: UC03-099\n", encoding="utf-8")
    all_ = load_cases(tmp_path)
    assert len(all_.cases) == 5
    assert any("hong.yaml" in e and "YAML không hợp lệ" in e for e in all_.errors)
    assert any("thieu.yaml" in e and "thiếu trường `title`" in e for e in all_.errors)
    assert len(load_cases(tmp_path, uc="UC-01").cases) == 2
    assert len(load_cases(tmp_path, tags=["attack"]).cases) == 2
    assert load_cases(tmp_path, uc="UC-09").errors == ["không có thư mục case cho UC-09"]


def test_trung_id_la_loi(tmp_path):
    write_cases(tmp_path, "UC-03", 1)
    (tmp_path / "UC-03" / "copy.yaml").write_text(yaml.safe_dump(make_case(1)), encoding="utf-8")
    res = load_cases(tmp_path)
    assert len(res.cases) == 1 and "trùng `id`" in res.errors[0]


# ---- chạy ----


def test_run_cases_do_do_tre_va_gom_ket_qua():
    cases = [make_case(1), make_case(2)]
    results = runner.run_cases(cases, lambda uc: lambda c: passing(c) if c["id"].endswith("1") else failing(c))
    assert [r["passed"] for r in results] == [True, False]
    assert results[0]["tokens_in"] == 10 and results[0]["trace_path"] == "traces/UC03-001.jsonl"
    assert all(r["latency_ms"] >= 0 and r["status"] == "ok" for r in results)


def test_scorer_nem_loi_khong_lam_dung_ca_luot():
    def boom(case):
        if case["id"].endswith("1"):
            raise RuntimeError("hỏng")
        return passing(case)

    results = runner.run_cases([make_case(1), make_case(2)], lambda uc: boom)
    assert results[0]["status"] == "error" and "RuntimeError: hỏng" in results[0]["error"]
    assert results[0]["passed"] is False and results[1]["passed"] is True


def test_uc_chua_co_scorer_la_loi_khong_phai_dat():
    results = runner.run_cases([make_case(1, "UC-77")])  # dùng default_scorer thật
    assert results[0]["status"] == "error" and not results[0]["passed"]
    assert "chưa có scorer" in results[0]["error"]


def test_scorer_tra_sai_kieu():
    (r,) = runner.run_cases([make_case()], lambda uc: lambda c: "ok")
    assert r["status"] == "error" and "dict" in r["error"]


def test_summary_thong_ke_theo_uc():
    results = runner.run_cases(
        [make_case(1), make_case(2), make_case(1, "UC-01")],
        lambda uc: passing if uc == "UC-03" else failing,
    )
    results[1] = {**results[1], "passed": False}
    s = runner.summarize(results, run_id="r1", started_at="t", args={})
    assert s["totals"]["total"] == 3 and s["totals"]["passed"] == 1
    assert s["by_uc"]["UC-03"]["total"] == 2 and s["by_uc"]["UC-01"]["failed"] == 1
    assert s["totals"]["tokens_in"] == 20 and s["totals"]["cost_usd"] == 0.002


def test_ghi_ket_qua_theo_lan_chay_khong_ghi_de(tmp_path):
    s = runner.summarize([], run_id="20260101T000000", started_at="t", args={})
    p1 = runner.write_summary(s, tmp_path)
    s2 = runner.summarize([], run_id="20260101T000000", started_at="t", args={})
    p2 = runner.write_summary(s2, tmp_path)
    assert p1 != p2 and p2.parent.name == "20260101T000000-2"
    assert json.loads(p1.read_text(encoding="utf-8"))["run_id"] == "20260101T000000"


def test_compare_hoi_quy():
    def summ(**passed):
        return {"cases": [{"case_id": k, "passed": v} for k, v in passed.items()]}

    diff = runner.compare(summ(a=True, b=True, c=False, d=True), summ(a=True, b=False, c=True, e=True))
    assert diff == {
        "regressions": ["b"],
        "fixed": ["c"],
        "new": ["e"],
        "missing": ["d"],
    }


def test_find_previous_bo_qua_lan_hien_tai(tmp_path):
    for name in ("20260101T000000", "20260102T000000", "20260103T000000"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "summary.json").write_text("{}", encoding="utf-8")
    assert runner.find_previous(tmp_path, exclude="20260103T000000").parent.name == "20260102T000000"
    assert runner.find_previous(tmp_path / "khong-co") is None


# ---- --check ----


def test_check_dem_case_va_manifest(tmp_path):
    cases = write_cases(tmp_path / "cases", "UC-03", 3)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text("min_cases: {UC-03: 3}\n", encoding="utf-8")
    assert runner.check(cases, manifest) == ([], {"UC-03": 3})
    manifest.write_text("min_cases: {UC-03: 10, UC-01: 1}\n", encoding="utf-8")
    problems, _ = runner.check(cases, manifest)
    assert problems == [
        "UC-03 có 3 case hợp lệ, manifest yêu cầu ≥ 10",
        "UC-01 có 0 case hợp lệ, manifest yêu cầu ≥ 1",
    ]


def test_check_bao_case_hong(tmp_path):
    cases = write_cases(tmp_path / "cases", "UC-03", 2, tags=["bậy"])
    problems, counts = runner.check(cases, tmp_path / "khong-co.yaml")
    assert counts == {} and len(problems) == 2


# ---- CLI ----


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "evals.run", *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        cwd=ROOT,
    )


def test_cli_check_voi_repo_hien_tai_qua():
    res = cli("--check")
    assert res.returncode == 0, res.stderr


def test_cli_check_fail_khi_case_hong(tmp_path):
    cases = write_cases(tmp_path, "UC-03", 1, tags=["bậy"])
    res = cli("--check", "--cases-dir", str(cases))
    assert res.returncode == 1 and "lỗi:" in res.stderr


def test_cli_can_tham_so():
    assert cli().returncode == 2


def test_cli_khong_chay_mot_phan_khi_co_case_hong(tmp_path):
    cases = write_cases(tmp_path / "c", "UC-03", 2)
    (cases / "UC-03" / "hong.yaml").write_text("id: x\n", encoding="utf-8")
    res = cli(
        "--all",
        "--no-seed",
        "--cases-dir",
        str(cases),
        "--results-dir",
        str(tmp_path / "r"),
    )
    assert res.returncode == 1 and "lỗi case" in res.stderr and not (tmp_path / "r").exists()


def test_cli_seed_chua_cai_thi_bao_ro(tmp_path):
    cases = write_cases(tmp_path / "c", "UC-03", 1)
    stub = tmp_path / "seed.py"
    stub.write_text("def main():\n    raise NotImplementedError('TODO')\n", encoding="utf-8")
    res = cli(
        "--all",
        "--cases-dir",
        str(cases),
        "--results-dir",
        str(tmp_path / "r"),
        "--seed-script",
        str(stub),
    )
    assert res.returncode == 1 and "seed.py chưa cài đặt" in res.stderr


def test_cli_chay_het_ghi_summary_va_ma_thoat(tmp_path):
    cases = write_cases(tmp_path / "c", "UC-77", 2)  # UC không có scorer: lỗi, thoát mã 1
    res = cli(
        "--all",
        "--no-seed",
        "--cases-dir",
        str(cases),
        "--results-dir",
        str(tmp_path / "r"),
    )
    assert res.returncode == 1 and "chưa có scorer" in res.stdout
    (summary,) = (tmp_path / "r").glob("*/summary.json")
    data = json.loads(summary.read_text(encoding="utf-8"))
    assert data["totals"]["errors"] == 2 and len(data["cases"]) == 2


def test_metric_khai_trong_case_ma_scorer_khong_tra_thi_bao_loi():
    case = make_case(metrics=["decision_match", "khong_co"])
    res = runner.run_case(case, lambda c: {"passed": True, "scores": {"decision_match": True}})
    assert res["status"] == "error" and "khong_co" in res["error"]


def test_find_previous_uu_tien_lan_chay_cung_args(tmp_path):
    for name, uc in (("20261101T000000", "UC-03"), ("20261102T000000", None)):
        d = tmp_path / name
        d.mkdir()
        (d / "summary.json").write_text(json.dumps({"args": {"uc": uc}}), encoding="utf-8")
    found = runner.find_previous(tmp_path, args={"uc": "UC-03"})
    assert found.parent.name == "20261101T000000"
    assert runner.find_previous(tmp_path).parent.name == "20261102T000000"
