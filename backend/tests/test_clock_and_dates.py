from datetime import date, datetime

from app.core.clock import IST, FrozenClock, available_reattempt_dates, validate_reattempt_date


def test_reattempt_window_excludes_sunday_without_expanding_window():
    # Friday 2026-12-18 -> window is Fri 18, Sat 19, (Sun 20 excluded), Mon 21
    friday_clock = FrozenClock(datetime(2026, 12, 18, 11, 0, tzinfo=IST))
    dates = available_reattempt_dates(friday_clock)
    assert dates == (date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 21))
    assert all(d.weekday() != 6 for d in dates)

    sunday_res = validate_reattempt_date(target_date=date(2026, 12, 20), clock=friday_clock)
    assert not sunday_res.valid
    assert sunday_res.reason == "SUNDAY_NOT_ALLOWED"
    assert sunday_res.valid_alternatives == dates
    assert not sunday_res.escalate_to_ops

    # Tuesday 2026-12-22 is +4 days -> outside window
    outside_res = validate_reattempt_date(target_date=date(2026, 12, 22), clock=friday_clock)
    assert not outside_res.valid
    assert outside_res.reason == "OUTSIDE_ALLOWED_WINDOW"


def test_reattempt_escalates_when_no_valid_dates_remain():
    monday_clock = FrozenClock(datetime(2026, 12, 21, 10, 0, tzinfo=IST))
    all_window = set(available_reattempt_dates(monday_clock))
    res = validate_reattempt_date(
        target_date=date(2026, 12, 21),
        clock=monday_clock,
        excluded_dates=all_window,
    )
    assert not res.valid
    assert res.escalate_to_ops is True
    assert res.valid_alternatives == ()
