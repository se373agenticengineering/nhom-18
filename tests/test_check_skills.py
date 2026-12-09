import importlib.util
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_skills.py"

spec = importlib.util.spec_from_file_location("check_skills", SCRIPT)
check_skills = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_skills)

STEPS = "\n".join(f"{i}. Do step {i}" for i in range(1, 6)) + "\n6. Run the Final check before returning\n"

GOOD = f"""---
name: demo
version: 0.1.0
owner_department: hr
description: Review a leave request against the balance and the policy
when_to_use: When a new leave request arrives
when_not_to_use: When the user asks about payroll
tools: [hr_mcp.get_balance]
---

## Inputs
x
## Outputs
x
## Steps
{STEPS}
## Constraints
x
## Examples
x
## Final check
x
"""


def skill(tmp_path, text, name="demo", dirs=True):
    path = tmp_path / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text.replace("name: demo\n", f"name: {name}\n"), encoding="utf-8")
    if dirs:
        (path.parent / "references").mkdir()
        (path.parent / "examples").mkdir()
    return path


def check(tmp_path, text, **kw):
    strict = kw.pop("strict", False)
    return check_skills.check_skill(skill(tmp_path, text, **kw), strict=strict)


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
    assert check(tmp_path, GOOD) == ([], [])


def test_thieu_truong_la_loi_ke_ca_when_not_to_use(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("when_not_to_use: When the user asks about payroll\n", ""))
    assert errors == ["thiếu trường `when_not_to_use`"]


def test_truong_de_trong_la_loi(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("version: 0.1.0", "version:"))
    assert errors == ["trường `version` để trống"]


def test_thieu_muc_hoac_sai_thu_tu(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("## Constraints\nx\n", ""))
    assert errors == ["thiếu mục: ## Constraints"]
    swapped = GOOD.replace("## Inputs\nx\n## Outputs\nx\n", "## Outputs\nx\n## Inputs\nx\n")
    errors, _ = check(tmp_path, swapped, name="demo2")
    assert errors and "thứ tự" in errors[0]


def test_muc_tieng_viet_cu_khong_con_hop_le(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("## Inputs", "## Đầu vào"))
    assert errors == ["thiếu mục: ## Inputs"]


def test_name_version_phong_ban(tmp_path):
    bad = (
        GOOD.replace("name: demo", "name: khac")
        .replace("0.1.0", "v1")
        .replace("owner_department: hr", "owner_department: xx")
    )
    assert len(check(tmp_path, bad)[0]) == 3


def test_khong_co_front_matter_hoac_yaml_hong(tmp_path):
    assert "front matter" in check(tmp_path, "## Inputs\n")[0][0]
    errors, _ = check(tmp_path, "---\nname: [oops\n---\n", name="demo2")
    assert "YAML" in errors[0]


def test_file_co_bom_van_doc_duoc(tmp_path):
    path = skill(tmp_path, GOOD)
    path.write_bytes(b"\xef\xbb\xbf" + GOOD.encode("utf-8"))
    assert check_skills.check_skill(path) == ([], [])


def test_do_dai_file(tmp_path):
    many_lines = GOOD + "x\n" * 200
    assert "dòng" in check(tmp_path, many_lines)[0][0]
    long_line = GOOD + "x" * 16_000 + "\n"
    errors, _ = check(tmp_path, long_line, name="demo2")
    assert any("ký tự" in e for e in errors)


def test_dem_ky_tu_sau_khi_chuan_hoa_nfc(tmp_path):
    # 15 000 chữ "ệ" ở dạng tổ hợp = 45 000 code point, sau NFC chỉ còn 15 000 ký tự: không vượt giới hạn
    decomposed = unicodedata.normalize("NFD", "ệ") * 15_000
    assert check(tmp_path, GOOD + decomposed + "\n") == ([], [])


def test_gioi_han_front_matter(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("name: demo", "name: " + "a" * 65))
    assert any("`name`" in e and "64" in e for e in errors)
    long_desc = GOOD.replace("Review a leave request against the balance and the policy", "d" * 1_025)
    errors, _ = check(tmp_path, long_desc, name="demo2")
    assert any("`description` dài" in e for e in errors)
    total = GOOD.replace("When a new leave request arrives", "w" * 1_000).replace(
        "When the user asks about payroll", "n" * 1_000
    )
    errors, _ = check(tmp_path, total, name="demo3")
    assert any("2048" in e for e in errors)


def test_todo_va_tools_rong_chi_canh_bao_tru_khi_strict(tmp_path):
    for i, value in enumerate(["TODO", "todo: viết sau", "[TODO]", "  Todo"]):
        text = GOOD.replace("When a new leave request arrives", f'"{value}"')
        assert check(tmp_path, text, name=f"a{i}")[1], value
        assert check(tmp_path, text, name=f"b{i}", strict=True)[0], value
    unquoted = GOOD.replace("When a new leave request arrives", "[TODO]")  # YAML hiểu là danh sách
    assert "phải là chuỗi" in check(tmp_path, unquoted, name="u")[0][0]
    empty_tools = GOOD.replace("tools: [hr_mcp.get_balance]", "tools: []")
    assert check(tmp_path, empty_tools, name="c") == ([], ["trường `tools` chưa điền ([])"])
    assert check(tmp_path, empty_tools, name="d", strict=True) == (["trường `tools` chưa điền ([])"], [])


def test_steps(tmp_path):
    assert check(tmp_path, GOOD.replace(STEPS, ""))[0] == []  # mục trống: chỉ cảnh báo
    assert check(tmp_path, GOOD.replace(STEPS, ""), name="b", strict=True)[0] == ["mục `## Steps` chưa viết"]
    few = GOOD.replace(STEPS, "1. a\n2. b\n3. Run the Final check\n")
    assert "3 bước" in check(tmp_path, few, name="c")[0][0]
    many = GOOD.replace(STEPS, "\n".join(f"{i}. s" for i in range(1, 9)) + "\n9. Final check\n")
    assert "9 bước" in check(tmp_path, many, name="d")[0][0]
    no_final = GOOD.replace("6. Run the Final check before returning", "6. Return the answer")
    assert check(tmp_path, no_final, name="e")[0] == ["bước cuối của `## Steps` phải nhắc tới `Final check`"]


def test_thieu_thu_muc_references_va_examples(tmp_path):
    errors, warnings = check(tmp_path, GOOD, dirs=False)
    assert errors == [] and len(warnings) == 2
    errors, _ = check(tmp_path, GOOD, name="s", dirs=False, strict=True)
    assert len(errors) == 2


def test_cli_ma_thoat(tmp_path):
    skill(tmp_path, GOOD)
    assert run(str(tmp_path)).returncode == 0
    skill(tmp_path, GOOD.replace("tools: [hr_mcp.get_balance]\n", ""), name="hong")
    res = run(str(tmp_path))
    assert res.returncode == 1 and "thiếu trường `tools`" in res.stdout


def test_skill_khung_qua_thuong_nhung_hong_khi_strict(tmp_path):
    # Tất cả skill thật trong repo đã hoàn thiện -> pass cả --strict
    assert run("--strict", str(ROOT / "skills")).returncode == 0

    # Skill khung (TODO / thiếu references) vẫn pass thường kèm cảnh báo nhưng fail --strict
    skeleton = GOOD.replace("Review a leave request against the balance and the policy", "TODO")
    skill(tmp_path, skeleton, name="khung")
    res = run(str(tmp_path))
    assert res.returncode == 0, res.stdout
    assert "cảnh báo" in res.stdout
    assert run("--strict", str(tmp_path)).returncode == 1


def test_heading_trong_khoi_code_khong_tinh(tmp_path):
    text = GOOD.replace("## Examples\nx\n", "## Examples\n```markdown\n## Outputs\nfoo\n```\n")
    errors, _ = check(tmp_path, text)
    assert errors == []


def test_todo_chi_bat_tu_nguyen_ban(tmp_path):
    _, warnings = check(tmp_path, GOOD.replace("Review a leave", "Todoist-style leave"))
    assert not any("description" in w for w in warnings)
    text = GOOD.replace("Review a leave request against the balance and the policy", "TODO viet sau")
    _, warnings = check(tmp_path, text, name="other")
    assert any("description" in w for w in warnings)


def test_final_check_khong_phan_biet_hoa_thuong(tmp_path):
    errors, _ = check(tmp_path, GOOD.replace("Run the Final check", "Run the final check"))
    assert errors == []


def test_buoc_con_thut_dau_dong_khong_dem(tmp_path):
    sub = "\n   1. sub a\n   2. sub b\n   3. sub c"
    errors, _ = check(tmp_path, GOOD.replace("3. Do step 3", "3. Do step 3" + sub))
    assert errors == []
