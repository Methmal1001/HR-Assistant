"""Real current date/time: today's attendance follows the clock, demo data refreshes daily, display format."""

import datetime as dt
import json

import pytest

from config.constants import NOT_CHECKED_IN
from scripts.generate_sample_data import DEFAULT_AS_OF, generate
from services.container import build_container
from services.demo_data import latest_working_day, refresh_if_stale
from utils.formatters import fmt_date_or_datetime, fmt_datetime, fmt_time

REF = DEFAULT_AS_OF  # 2026-12-10, a Thursday


def at(hour, minute=0):
    return lambda: dt.datetime(REF.year, REF.month, REF.day, hour, minute)


def test_display_formats():
    assert fmt_datetime(dt.datetime(2026, 12, 11, 9, 45)) == "11 Dec 2026, 09:45 AM"
    assert fmt_datetime(dt.datetime(2026, 12, 11, 15, 5)) == "11 Dec 2026, 03:05 PM"
    assert fmt_time(dt.time(8, 42)) == "08:42 AM"
    assert fmt_date_or_datetime(dt.date(2026, 12, 10)) == "10 Dec 2026"


def test_before_shift_nobody_has_checked_in(settings):
    svc = build_container(settings, clock=at(7, 0))
    s = svc.attendance.daily_summary(REF)
    assert s.present == s.late == s.absent == 0
    assert s.not_checked_in == s.scheduled - s.on_leave > 0
    assert svc.attendance.as_of() == dt.datetime(2026, 12, 10, 7, 0)


def test_morning_shows_arrivals_so_far(settings):
    evening = build_container(settings, clock=at(19)).attendance.daily_summary(REF)
    morning_svc = build_container(settings, clock=at(8, 50))
    morning = morning_svc.attendance.daily_summary(REF)
    assert morning.scheduled == evening.scheduled and morning.on_leave == evening.on_leave
    assert morning.absent == 0  # nobody is absent before the noon cutoff
    assert morning.present == evening.present  # on-time arrivals are all before 08:45
    assert morning.late <= evening.late
    assert morning.attended + morning.not_checked_in == evening.attended + evening.absent

    today = morning_svc.attendance.records(REF, REF)
    arrived = today[today["check_in"].notna()]
    assert all(t <= dt.time(8, 50) for t in arrived["check_in"])
    assert arrived["check_out"].isna().all()  # still at work at 08:50
    assert today[today["status"] == NOT_CHECKED_IN]["check_in"].isna().all()


def test_after_noon_missing_employees_are_absent(settings):
    noon = build_container(settings, clock=at(12, 30)).attendance.daily_summary(REF)
    evening = build_container(settings, clock=at(19)).attendance.daily_summary(REF)
    assert (noon.present, noon.late, noon.absent, noon.not_checked_in) == (
        evening.present, evening.late, evening.absent, 0)


def test_past_days_are_never_changed(settings):
    a = build_container(settings, clock=at(7)).attendance.daily_summary(dt.date(2026, 12, 9))
    b = build_container(settings, clock=at(19)).attendance.daily_summary(dt.date(2026, 12, 9))
    assert a == b and a.not_checked_in == 0


def test_latest_working_day():
    assert latest_working_day(dt.date(2026, 12, 11)) == dt.date(2026, 12, 11)  # Friday
    assert latest_working_day(dt.date(2026, 12, 13)) == dt.date(2026, 12, 11)  # Sunday -> Friday


def _ref(path):
    return json.loads((path / "attendance.json").read_text(encoding="utf-8"))["meta"]["reference_date"]


def test_demo_data_refreshes_to_today(tmp_path):
    generate(tmp_path, as_of=dt.date(2026, 12, 10))
    assert refresh_if_stale(tmp_path, today=dt.date(2026, 12, 14)) is True  # Monday
    assert _ref(tmp_path) == "2026-12-14"
    assert refresh_if_stale(tmp_path, today=dt.date(2026, 12, 14)) is False  # already current


def test_refresh_never_touches_non_demo_data(tmp_path):
    generate(tmp_path, as_of=dt.date(2026, 12, 10))
    path = tmp_path / "attendance.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["meta"]["note"] = "Real company data"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert refresh_if_stale(tmp_path, today=dt.date(2026, 12, 14)) is False
    assert _ref(tmp_path) == "2026-12-10"


def test_refresh_ignores_missing_data(tmp_path):
    assert refresh_if_stale(tmp_path / "nothing-here", today=dt.date(2026, 12, 14)) is False


@pytest.mark.parametrize("hour", [7, 9, 19])
def test_ai_context_states_current_time(settings, hour):
    svc = build_container(settings, clock=at(hour))
    overview = svc.ai.build_context("Give me today's attendance summary.").facts
    assert f"Current date and time: {fmt_datetime(dt.datetime(2026, 12, 10, hour, 0))}" in overview
