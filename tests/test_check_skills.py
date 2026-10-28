import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_skills.py"

spec = importlib.util.spec_from_file_location("check_skills", SCRIPT)
check_skills = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_skills)

GOOD = """---
name: demo
version: 0.1.0
owner_department: hr
description: Rà soát đơn nghỉ phép
when_to_use: Khi có đơn nghỉ phép mới
tools: [hr_mcp.get_balance]
---

## Đầu vào
x
## Đầu ra
x
## Các bước
x
## Ràng buộc
x
## Ví dụ
x
## Final check
x
"""


def skill(tmp_path, text, name="demo"):
    path = tmp_path / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def run(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
    )


def test_skill_day_du_dat(tmp_path):
    assert check_skills.check_skill(skill(tmp_path, GOOD)) == ([], [])


def test_thieu_truong_la_loi(tmp_path):
    errors, _ = check_skills.check_skill(skill(tmp_path, GOOD.replace("when_to_use: Khi có đơn nghỉ phép mới\n", "")))
    assert errors == ["thiếu trường `when_to_use`"]


def test_truong_de_trong_la_loi(tmp_path):
    errors, _ = check_skills.check_skill(skill(tmp_path, GOOD.replace("version: 0.1.0", "version:")))
    assert errors == ["trường `version` để trống"]


def test_thieu_muc_trong_than_la_loi(tmp_path):
    errors, _ = check_skills.check_skill(skill(tmp_path, GOOD.replace("## Ràng buộc\nx\n", "")))
    assert errors == ["thiếu mục: ## Ràng buộc"]


def test_sai_thu_tu_muc(tmp_path):
    swapped = GOOD.replace("## Đầu vào\nx\n## Đầu ra\nx\n", "## Đầu ra\nx\n## Đầu vào\nx\n")
    errors, _ = check_skills.check_skill(skill(tmp_path, swapped))
    assert errors and "thứ tự" in errors[0]


def test_name_phai_trung_thu_muc_version_va_phong_ban(tmp_path):
    bad = (
        GOOD.replace("name: demo", "name: khac")
        .replace("0.1.0", "v1")
        .replace("owner_department: hr", "owner_department: xx")
    )
    errors, _ = check_skills.check_skill(skill(tmp_path, bad))
    assert len(errors) == 3


def test_khong_co_front_matter_hoac_yaml_hong(tmp_path):
    assert "front matter" in check_skills.check_skill(skill(tmp_path, "## Đầu vào\n"))[0][0]
    errors, _ = check_skills.check_skill(skill(tmp_path, "---\nname: [oops\n---\n", name="demo2"))
    assert "YAML" in errors[0]


def test_todo_chi_canh_bao_tru_khi_strict(tmp_path):
    path = skill(tmp_path, GOOD.replace("Rà soát đơn nghỉ phép", "TODO"))
    assert check_skills.check_skill(path) == ([], ["trường `description` còn TODO"])
    assert check_skills.check_skill(path, strict=True) == (["trường `description` còn TODO"], [])


def test_cli_ma_thoat(tmp_path):
    skill(tmp_path, GOOD)
    assert run(str(tmp_path)).returncode == 0
    skill(tmp_path, GOOD.replace("hr_mcp", "hr_mcp").replace("tools: [hr_mcp.get_balance]\n", ""), name="hong")
    res = run(str(tmp_path))
    assert res.returncode == 1 and "thiếu trường `tools`" in res.stdout


def test_skill_trong_repo_khong_co_loi_cau_truc():
    res = run(str(ROOT / "skills"))
    assert res.returncode == 0, res.stdout
