"""Dựng nội dung báo cáo gửi người dùng (tiếng Việt). Bảng số do **code** điền từ `MetricSection`.

LLM chỉ viết đoạn nhận xét (`narrative`), không bao giờ viết con số vào bảng. Báo cáo thiếu nhóm nào thì dòng cảnh báo
đứng **đầu** tin, trước mọi số liệu, để người đọc không hiểu nhầm là báo cáo đủ.
"""

from __future__ import annotations

from opsagent.scheduler.schemas import MetricSection, WeeklyReport

TITLES = {
    "revenue_by_branch": "Doanh thu theo chi nhánh",
    "top_items": "Món bán chạy",
    "stock_below_min": "Tồn kho dưới mức tối thiểu",
    "staff_on_leave": "Nhân viên nghỉ phép (đã duyệt)",
    "payables_due": "Công nợ đến hạn",
}


# Tên quán hiển thị cho người đọc; mã lạ thì giữ nguyên mã.
BRANCH_NAMES = {
    "q1": "Quán Quận 1",
    "q3": "Quán Quận 3",
    "binh_thanh": "Quán Bình Thạnh",
    "phu_nhuan": "Quán Phú Nhuận",
    "thu_duc": "Quán Thủ Đức",
    "kho_go_vap": "Kho Gò Vấp",
    "hq": "Trụ sở",
}


def branch_name(code: object) -> str:
    return BRANCH_NAMES.get(str(code), str(code))


def vnd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


def _window(section: MetricSection) -> str:
    w = section.data.get("window")
    return f" ({w['from']} đến {w['to']})" if w else f" (tại {section.as_of})" if section.as_of else ""


def _lines(section: MetricSection) -> list[str]:
    d, m = section.data, section.metric
    if m == "revenue_by_branch":
        rows = [f"- {branch_name(r['branch'])}: {vnd(r['revenue'])} ({r['orders']} đơn)" for r in d["branches"]]
        return rows + [f"Tổng: {vnd(d['total_revenue'])} ({d['total_orders']} đơn)"] if rows else ["Không có đơn hàng."]
    if m == "top_items":
        return [f"- {r['item']}: {r['qty']} ly, {vnd(r['revenue'])}" for r in d["items"]] or ["Không có đơn hàng."]
    if m == "stock_below_min":
        rows = [
            f"- {r['name']} tại {branch_name(r['branch'])}: còn {r['quantity']}, tối thiểu {r['min']}"
            for r in d["items"]
        ]
        return rows or ["Không có mặt hàng nào dưới mức tối thiểu."]
    if m == "staff_on_leave":
        rows = [f"- {r['name']} ({branch_name(r['branch'])}): {r['date_from']} đến {r['date_to']}" for r in d["leaves"]]
        return rows or ["Không có ai nghỉ phép đã duyệt."]
    rows = [f"- {r['invoice_no']} {r['supplier']}: {vnd(r['amount'])}, hạn {r['due_date']}" for r in d["invoices"]]
    rows = rows + [f"Tổng: {vnd(d['total_amount'])}"] if rows else ["Không có hoá đơn đến hạn."]
    return [*rows, "Hạn thanh toán là số xấp xỉ (ngày hoá đơn hoặc phiếu nhập + 15 ngày)."]


def _section(section: MetricSection) -> str:
    title = TITLES[section.metric]
    if section.status == "denied":
        return f"{title}\nKhông có quyền xem."
    if section.status == "missing":
        why = section.error.message if section.error else "nguồn lỗi"
        return f"{title}\nThiếu số liệu: {why}."
    return f"{title}{_window(section)}\n" + "\n".join(_lines(section))


def warning_line(report: WeeklyReport) -> str | None:
    by_metric = {s.metric: s for s in report.sections}
    parts = []
    for metric in report.incomplete:
        section = by_metric[metric]
        parts.append(
            f"{TITLES[metric].lower()} ({'không có quyền xem' if section.status == 'denied' else 'lỗi nguồn'})"
        )
    return f"⚠ Báo cáo chưa đủ, thiếu: {'; '.join(parts)}." if parts else None


def render_report(report: WeeklyReport) -> str:
    out = [f"Báo cáo định kỳ kỳ {report.period}"]
    if warning := warning_line(report):
        out.append(warning)
    out += [_section(s) for s in report.sections]
    if report.narrative:
        out.append("Nhận xét\n" + report.narrative)
    return "\n\n".join(out)
