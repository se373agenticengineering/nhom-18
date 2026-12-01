"""Validator lớp (b): đối chiếu số liệu báo cáo với truy vấn trực tiếp vào nguồn (UC-06, issue #54)."""

import json
import sqlite3
from contextlib import closing
from datetime import timedelta

import pytest

from opsagent.graph.report import ReportWorkflow
from opsagent.scheduler.channel import RecordingChannel
from opsagent.scheduler.metrics import SqliteSources
from opsagent.scheduler.schemas import WeeklyReport
from opsagent.scheduler.validator import SourceValidator

from .conftest import ALL_METRICS, DIRECTOR, MANAGER, PERIOD, SCHEDULED, make_job

NOW = SCHEDULED + timedelta(seconds=5)


def report_for(db_dir, owner=DIRECTOR):
    sources = SqliteSources(db_dir)
    sections = [sources.collect(m, owner, SCHEDULED, "week") for m in ALL_METRICS]
    return WeeklyReport(
        job_id="job_rep01",
        period=PERIOD,
        sections=sections,
        incomplete=[s.metric for s in sections if s.status != "ok"],
    )


def test_untouched_report_matches_the_source_for_every_metric(db_dir):
    assert SourceValidator(db_dir)(report_for(db_dir)) == {}


def test_a_changed_figure_is_caught_for_that_metric_only(db_dir):
    report = report_for(db_dir)
    revenue = report.sections[0]
    revenue.data["total_revenue"] += 1
    assert SourceValidator(db_dir)(report) == {"revenue_by_branch": "lệch nguồn ở: total_revenue"}


def test_a_figure_that_drifted_after_collection_is_caught(db_dir):
    report = report_for(db_dir)
    with closing(sqlite3.connect(db_dir / "crm.db")) as conn:
        conn.execute("UPDATE orders SET total_amount = total_amount + 1000")
        conn.commit()
    bad = SourceValidator(db_dir)(report)
    assert "revenue_by_branch" in bad and "stock_below_min" not in bad


def test_missing_and_denied_sections_have_nothing_to_check(db_dir):
    report = report_for(db_dir, owner=MANAGER)  # trưởng phòng Vận hành: công nợ là denied
    assert report.sections[4].status == "denied"
    assert SourceValidator(db_dir)(report) == {}


def test_unreadable_source_counts_as_a_mismatch(tmp_path, db_dir):
    report = report_for(db_dir)
    bad = SourceValidator(tmp_path / "khong_co")(report)
    assert set(bad) == set(ALL_METRICS)
    assert all(why.startswith("không đối chiếu được") for why in bad.values())


@pytest.mark.parametrize(
    "query",
    [
        {"db": "../x.db", "sql": "SELECT 1", "params": []},
        {"db": "ledger.db", "sql": "DELETE FROM invoices", "params": []},
    ],
)
def test_validator_refuses_queries_that_are_not_a_select_on_a_source_db(db_dir, query):
    report = report_for(db_dir)
    report.sections[4].source_query = json.dumps(query)
    assert "payables_due" in SourceValidator(db_dir)(report)
    with closing(sqlite3.connect(db_dir / "ledger.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0] > 0


# ---- trong workflow ----


class Wf:
    def __init__(self, tmp_path, db_dir, tamper=None, **kwargs):
        real = SqliteSources(db_dir).collect

        def collect(metric, owner, scheduled_for, unit):
            section = real(metric, owner, scheduled_for, unit)
            if tamper and metric == tamper:
                section.data["total_revenue"] = 99_999_999  # số trong báo cáo khác nguồn
            return section

        self.channel = RecordingChannel()
        self.wf = ReportWorkflow(
            tmp_path / "var",
            sender=self.channel,
            collect=collect,
            clock=lambda: NOW,
            audit_path=tmp_path / "audit.jsonl",
            trace_root=tmp_path / "traces",
            source_validator=SourceValidator(db_dir),
            **kwargs,
        )
        self.job = make_job()
        self.wf.jobs.add_checked(self.job, 99, NOW)

    def audit(self, tmp_path):
        text = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
        return [json.loads(x) for x in text.splitlines()]


def test_matching_report_is_sent_unchanged(tmp_path, db_dir):
    w = Wf(tmp_path, db_dir)
    try:
        assert w.wf.trigger(w.job.job_id, PERIOD, SCHEDULED).status == "sent"
        text = w.channel.messages[0][1]
        assert "⚠" not in text and "46.200.000đ" in text
    finally:
        w.wf.close()


def test_a_mismatched_group_is_withheld_named_in_the_warning_and_audited(tmp_path, db_dir):
    w = Wf(tmp_path, db_dir, tamper="revenue_by_branch", narrator=lambda r, f: "Doanh thu rất tốt.")
    try:
        assert w.wf.trigger(w.job.job_id, PERIOD, SCHEDULED).status == "sent"
        text = w.channel.messages[0][1]
        assert "99.999.999" not in text and "Nhận xét" not in text  # số sai không đi, nhận xét bị bỏ
        assert "⚠ Báo cáo chưa đủ, thiếu: doanh thu theo chi nhánh" in text
        assert "số liệu không khớp nguồn khi đối chiếu" in text
        assert "Món bán chạy" in text and "Tồn kho" in text  # các nhóm khớp vẫn gửi
        reasons = [r["reason"] for r in w.audit(tmp_path)]
        assert any(r.startswith("source_mismatch revenue_by_branch") for r in reasons)
    finally:
        w.wf.close()


def test_production_path_enables_the_source_check_by_default(tmp_path, db_dir):
    wf = ReportWorkflow(tmp_path / "var", sender=RecordingChannel(), db_dir=db_dir)
    try:
        assert isinstance(wf.source_validator, SourceValidator) and wf.source_validator.db_dir == db_dir
    finally:
        wf.close()
