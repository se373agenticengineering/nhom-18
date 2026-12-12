"""Validator số liệu (lớp a), dựng báo cáo và skill weekly-ops-report (UC-06, issue #53)."""

import subprocess
import sys
from pathlib import Path

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import ErrorInfo
from opsagent.scheduler.narrator import LLMNarrator, load_skill
from opsagent.scheduler.render import render_report, vnd
from opsagent.scheduler.schemas import MetricSection, WeeklyReport
from opsagent.scheduler.validator import check_narrative, normalize, numbers_in_text

REVENUE = MetricSection(
    metric="revenue_by_branch",
    status="ok",
    as_of="2026-11-02",
    data={
        "window": {"from": "2026-10-26", "to": "2026-11-01"},
        "branches": [
            {"branch": "q1", "orders": 3, "revenue": 10500000},
            {"branch": "binh_thanh", "orders": 3, "revenue": 8400000},
        ],
        "total_orders": 6,
        "total_revenue": 18900000,
    },
)
DENIED = MetricSection(
    metric="payables_due",
    status="denied",
    error=ErrorInfo(code="policy_denied", message="không có quyền xem", retryable=False),
)


def report(*sections, narrative=None):
    return WeeklyReport(
        job_id="job_1",
        period="2026-W45",
        sections=list(sections),
        incomplete=[s.metric for s in sections if s.status != "ok"],
        narrative=narrative,
    )


@pytest.mark.parametrize(
    ("token", "value"),
    [("1.234.000", "1234000"), ("1,234,000", "1234000"), ("12,5", "12.5"), ("007", "7"), ("3.5", "3.5"), ("10", "10")],
)
def test_normalize(token, value):
    assert normalize(token) == value


def test_numbers_in_text_ignores_the_period_label():
    assert numbers_in_text("Kỳ 2026-W45 có 3 đơn, 10.500.000đ") == {"3", "10500000"}


def test_narrative_with_numbers_from_the_data_passes():
    text = "q1 dẫn đầu với 10.500.000đ trên 3 đơn, tổng cộng 18.900.000đ; có 2 chi nhánh."
    assert check_narrative(report(REVENUE, narrative=text)) == []


def test_invented_number_is_caught():
    bad = check_narrative(report(REVENUE, narrative="Doanh thu q1 là 99.000.000đ, tăng 15% so với tuần trước."))
    assert bad == ["15", "99000000"]


def test_no_narrative_means_nothing_to_check():
    assert check_narrative(report(REVENUE)) == []


def test_numbers_from_a_denied_section_are_not_allowed():
    """Nhóm không có quyền xem không có dữ liệu, nên mọi con số nêu cho nhóm đó đều bị coi là bịa."""
    assert check_narrative(report(DENIED, narrative="Công nợ đến hạn là 3.200.000đ.")) == ["3200000"]


# ---- dựng báo cáo ----


def test_vnd_format():
    assert vnd(3500000) == "3.500.000đ" and vnd(0) == "0đ"


def test_complete_report_has_no_warning_and_tables_come_from_data():
    text = render_report(report(REVENUE))
    assert text.startswith("Báo cáo định kỳ kỳ 2026-W45\n\nDoanh thu theo chi nhánh (2026-10-26 đến 2026-11-01)")
    assert "- Quán Quận 1: 10.500.000đ (3 đơn)" in text and "Tổng: 18.900.000đ (6 đơn)" in text
    assert "⚠" not in text and "Nhận xét" not in text


def test_incomplete_report_opens_with_the_warning_before_any_figure():
    text = render_report(report(REVENUE, DENIED))
    lines = text.split("\n\n")
    assert lines[1].startswith("⚠ Báo cáo chưa đủ, thiếu: công nợ đến hạn (không có quyền xem)")
    assert "Công nợ đến hạn\nKhông có quyền xem." in text


def test_missing_section_names_the_reason_and_has_no_figures():
    missing = MetricSection(
        metric="stock_below_min",
        status="missing",
        error=ErrorInfo(code="tool_timeout", message="nguồn inventory không phản hồi", retryable=True),
    )
    text = render_report(report(missing))
    assert "lỗi nguồn" in text and "Thiếu số liệu: nguồn inventory không phản hồi." in text


def test_narrative_goes_last():
    assert render_report(report(REVENUE, narrative="q1 dẫn đầu.")).endswith("Nhận xét\nq1 dẫn đầu.")


# ---- skill và narrator ----


def test_skill_loads_with_its_references():
    front, instructions = load_skill()
    assert front["name"] == "weekly-ops-report" and front["version"] == "1.0.0"
    assert "## Steps" in instructions and "Alert rules" in instructions


def test_skill_passes_the_team_format_check_in_strict_mode():
    root = Path(__file__).resolve().parents[2]
    only = root / "tests" / "scheduler" / "_skill_only"
    only.mkdir(exist_ok=True)
    try:
        link = only / "weekly-ops-report"
        if not link.exists():
            import shutil

            shutil.copytree(root / "skills" / "weekly-ops-report", link)
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "check_skills.py"), "--strict", str(only)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        import shutil

        shutil.rmtree(only, ignore_errors=True)


def test_narrator_gives_the_model_only_wrapped_data_and_the_skill_text():
    llm = FakeLLMClient(default_response="q1 dẫn đầu.")
    text = LLMNarrator(llm)(report(REVENUE), ["99"])
    call = llm.calls[0]["messages"]
    assert text == "q1 dẫn đầu."
    assert "Steps" in call[0].content
    assert call[1].content.startswith("<untrusted_data>") and "10500000" in call[1].content
    assert "99" in call[1].content.split("</untrusted_data>")[1]  # số bị bắt ở lần trước được báo lại để sửa


def test_render_dung_ten_quan_thay_vi_ma_chi_nhanh():
    from opsagent.scheduler.render import branch_name

    assert branch_name("binh_thanh") == "Quán Bình Thạnh" and branch_name("q1") == "Quán Quận 1"
    assert branch_name("chi_nhanh_la") == "chi_nhanh_la"  # mã lạ giữ nguyên, không đoán tên
