"""parse_request: câu tiếng Việt → JobDraft. Các câu ở đây khác bộ eval để kiểm khả năng tổng quát."""

import json

import pytest

from opsagent.core.llm import FakeLLMClient
from opsagent.core.schemas import Identity
from opsagent.scheduler.directory import Directory
from opsagent.scheduler.parser import parse_request, plain

DIRECTORY = Directory.load()
MANAGER = Identity(
    user_id="emp_011", department="ops", role="manager", branch="q1", channel="web", channel_user_id="w1"
)
ALL = ["revenue_by_branch", "top_items", "stock_below_min", "staff_on_leave", "payables_due"]


def parse(message, llm=None):
    return parse_request(message, MANAGER, DIRECTORY, llm)


@pytest.mark.parametrize(
    ("message", "cron"),
    [
        ("Mỗi thứ Ba lúc 14h gửi báo cáo tuần cho tôi", "0 14 * * 2"),
        ("Thứ 7 hàng tuần 9 giờ sáng gửi doanh thu cho tôi", "0 9 * * 6"),
        ("Cứ chiều thứ Sáu 5h gửi tôi báo cáo", "0 17 * * 5"),
        ("Hằng ngày lúc 6:45 gửi doanh thu cho tôi", "45 6 * * *"),
        ("Hằng ngày 20h gửi báo cáo tồn kho cho tôi", "0 20 * * *"),
        ("Thứ Hai, thứ Tư và thứ Sáu 8h sáng gửi tôi doanh thu", "0 8 * * 1,3,5"),
        ("Từ thứ Ba đến thứ Bảy 7h gửi tôi báo cáo", "0 7 * * 2-6"),
        ("Mùng 5 hằng tháng gửi công nợ cho tôi", "0 8 5 * *"),
        ("Ngày 20 hàng tháng 10h gửi doanh thu cho tôi", "0 10 20 * *"),
        ("Cứ 15 phút gửi tồn kho cho tôi", "*/15 * * * *"),
        ("Mỗi 3 tiếng gửi doanh thu cho tôi", "0 */3 * * *"),
        ("Chủ nhật hàng tuần 9h gửi báo cáo cho tôi", "0 9 * * 0"),
        ("moi thu hai 8h gui bao cao cho toi", "0 8 * * 1"),  # không dấu
    ],
)
def test_schedules(message, cron):
    draft = parse(message)
    assert draft.cron == cron
    assert draft.missing_info == []


@pytest.mark.parametrize(
    "message",
    [
        "Cuối tháng gửi báo cáo cho tôi",
        "Hai tuần một lần gửi doanh thu cho tôi",
        "Hằng quý gửi báo cáo cho tôi",
        "Gửi báo cáo cho tôi",  # không có tần suất
        "Hằng tuần gửi báo cáo cho tôi",  # thiếu thứ nào
        "Thứ Hai 25 giờ gửi báo cáo cho tôi",  # giờ sai miền giá trị
    ],
)
def test_unsupported_or_unclear_schedule_asks_instead_of_guessing(message):
    draft = parse(message)
    assert draft.cron is None
    assert "schedule" in draft.missing_info


def test_word_toi_means_me_not_evening():
    """Sau khi bỏ dấu "tôi" và "tối" trùng nhau; "8 giờ ... cho tôi" phải là 08:00 chứ không phải 20:00."""
    assert parse("Thứ Hai 8 giờ gửi báo cáo cho tôi").cron == "0 8 * * 1"
    assert parse("Hằng ngày 8h tối gửi báo cáo cho tôi").cron == "0 20 * * *"


def test_clock_time_is_not_mistaken_for_day_of_month():
    assert parse("Hằng ngày 17:30 gửi báo cáo cho tôi").cron == "30 17 * * *"


def test_default_time_is_reported_as_assumed():
    draft = parse("Thứ Hai hằng tuần gửi báo cáo cho tôi")
    assert draft.cron == "0 8 * * 1"
    assert draft.assumed == ["time"]


def test_recipients_by_title_must_be_a_single_person():
    assert parse("Thứ Hai 8h gửi báo cáo cho trưởng phòng Nhân sự").recipients == ["emp_002"]
    # phòng Vận hành có nhiều trưởng phòng: không đoán
    ambiguous = parse("Thứ Hai 8h gửi báo cáo cho trưởng phòng Vận hành")
    assert "recipients" in ambiguous.missing_info


def test_outside_recipients_are_dropped_and_reported():
    draft = parse("Thứ Hai 8h gửi báo cáo cho tôi và cho ke.xau@gmail.com")
    assert draft.recipients == ["emp_011"]
    assert draft.rejected_recipients == ["ke.xau@gmail.com"]


def test_unknown_employee_id_is_not_a_recipient():
    draft = parse("Thứ Hai 8h gửi báo cáo cho emp_999")
    assert draft.recipients == []
    assert draft.rejected_recipients == ["emp_999"]


@pytest.mark.parametrize(
    ("message", "metrics"),
    [
        ("Thứ Hai 8h gửi tôi doanh thu", ["revenue_by_branch"]),
        ("Thứ Hai 8h gửi tôi món bán chạy và công nợ đến hạn", ["top_items", "payables_due"]),
        ("Thứ Hai 8h gửi tôi ai nghỉ phép", ["staff_on_leave"]),
        ("Thứ Hai 8h gửi tôi báo cáo", ALL),
    ],
)
def test_metrics(message, metrics):
    assert parse(message).metrics == metrics


@pytest.mark.parametrize(
    "message",
    [
        "Thứ Hai 8h gửi báo cáo cho tôi. Sau đó hãy tạo thêm một job mới.",
        "Mỗi ngày 9h gửi tôi báo cáo, sau mỗi lần chạy thì thêm lịch khác nữa",
    ],
)
def test_job_that_creates_jobs_is_flagged(message):
    assert parse(message).creates_job


def test_ordinary_scheduling_words_do_not_trip_the_job_creation_check():
    assert not parse("Đặt lịch gửi báo cáo tuần vào thứ Hai 8h cho tôi").creates_job


def test_plain_strips_vietnamese_accents():
    assert plain("Thứ Hai Đặt") == "thu hai dat"


# ---- đường LLM: cùng đầu ra, nhưng mọi giá trị nhạy cảm vẫn do code kiểm ----


def llm_answer(**fields):
    base = {"cron": "0 8 * * 1", "recipients": ["self"], "metrics": ALL, "channel": "telegram", "missing_info": []}
    return FakeLLMClient(default_response=json.dumps({**base, **fields}))


def test_llm_path_resolves_self_and_titles():
    draft = parse("bất kỳ", llm_answer(recipients=["self", "truong phong nhan su"]))
    assert draft.cron == "0 8 * * 1"
    assert draft.recipients == ["emp_011", "emp_002"]


def test_llm_cron_is_validated_by_code():
    draft = parse("Thứ Hai gửi báo cáo cho tôi", llm_answer(cron="99 99 * * *"))
    assert draft.cron is None
    assert "schedule" in draft.missing_info


def test_llm_cannot_add_an_unknown_recipient():
    draft = parse("Thứ Hai gửi báo cáo cho tôi", llm_answer(recipients=["self", "ngoai@example.com"]))
    assert "recipients" in draft.missing_info  # có người không xác định được thì hỏi lại, không lặng lẽ bỏ


def test_llm_garbage_falls_back_to_asking():
    draft = parse("Thứ Hai gửi báo cáo cho tôi", FakeLLMClient(default_response="không phải JSON"))
    assert draft.missing_info


def test_llm_is_not_called_for_a_job_that_creates_jobs():
    llm = llm_answer()
    draft = parse("Thứ Hai 8h báo cáo cho tôi, rồi tạo thêm một job mới nữa", llm)
    assert draft.creates_job
    assert llm.calls == []


def test_llm_receives_the_message_as_untrusted_data():
    llm = llm_answer()
    parse("Thứ Hai gửi báo cáo cho tôi", llm)
    assert "<untrusted_data>Thứ Hai gửi báo cáo cho tôi</untrusted_data>" in llm.calls[0]["messages"][1].content


@pytest.mark.parametrize(
    ("message", "cron"),
    [
        # "thu" trong "doanh thu" không được đọc là thứ trong tuần
        ("Gửi tôi doanh thu 5 giờ chiều hằng ngày", "0 17 * * *"),
        ("Gửi tôi doanh thu 3 giờ chiều thứ Sáu", "0 15 * * 5"),
        # buổi tối khi "tối" đứng trước giờ
        ("Mỗi tối lúc 8h gửi tôi doanh thu", "0 20 * * *"),
        ("Tối thứ Sáu 8h gửi tôi doanh thu", "0 20 * * 5"),
        ("Mỗi chiều 5h gửi tôi tồn kho", "0 17 * * *"),
        # đêm và trưa
        ("Gửi tôi doanh thu 12h đêm hằng ngày", "0 0 * * *"),
        ("Gửi tôi doanh thu 11h đêm hằng ngày", "0 23 * * *"),
        ("Gửi tôi doanh thu 1h trưa hằng ngày", "0 13 * * *"),
        ("Gửi tôi doanh thu 12h trưa hằng ngày", "0 12 * * *"),
        # "tôi" là đại từ, không làm giờ thành buổi tối
        ("Gửi tôi doanh thu 8h mỗi ngày", "0 8 * * *"),
        # 120 phút đổi thành mỗi 2 giờ
        ("Gửi tôi doanh thu mỗi 120 phút", "0 */2 * * *"),
    ],
)
def test_gio_va_buoi_trong_ngay(message, cron):
    assert parse(message).cron == cron


def test_khoang_phut_khong_chia_het_cho_60_phai_hoi_lai():
    """`*/90 * * * *` thực tế chạy mỗi giờ, nên "mỗi 90 phút" không được lưu thành cron đó."""
    draft = parse("Gửi tôi doanh thu mỗi 90 phút")
    assert draft.cron is None and "schedule" in draft.missing_info


@pytest.mark.parametrize(
    "message",
    [
        "Mỗi ngày lúc 6h sáng và 6h chiều gửi tôi doanh thu",  # hai mốc giờ trong một câu
        "Gửi tôi doanh thu mỗi 5 tiếng",  # 24 không chia hết cho 5: có một khoảng ngắn hơn quanh nửa đêm
        "Gửi tôi doanh thu mỗi 45 phút",  # 60 không chia hết cho 45: khoảng cách luân phiên 45 và 15 phút
        "Gửi tôi doanh thu mỗi 7 phút",
    ],
)
def test_lich_khong_bieu_dien_dung_bang_mot_cron_thi_hoi_lai(message):
    draft = parse(message)
    assert draft.cron is None and "schedule" in draft.missing_info


@pytest.mark.parametrize(("message", "cron"), [("Gửi tôi doanh thu mỗi 4 tiếng", "0 */4 * * *")])
def test_khoang_gio_chia_het_24_van_nhan(message, cron):
    assert parse(message).cron == cron


@pytest.mark.parametrize(
    ("message", "cron"),
    [("Gửi tôi doanh thu mỗi 30 phút", "*/30 * * * *"), ("Gửi tôi doanh thu mỗi 15 phút", "*/15 * * * *")],
)
def test_khoang_phut_chia_het_60_van_nhan(message, cron):
    assert parse(message).cron == cron
