"""Employee, attendance, leave and dashboard calculations."""

import datetime as dt

import pytest

from services.attendance_service import attendance_rate
from services.leave_service import LeaveActionError

REF = dt.date(2026, 12, 10)


# --- Employees -------------------------------------------------------------------
def test_headcount_excludes_resigned(container):
    head = container.employees.headcount()
    assert head["current"] == head["total_records"] - head["resigned"]
    assert head["current"] == sum(v for k, v in head["by_status"].items() if k != "Resigned")
    assert container.employees.department_distribution()["employees"].sum() == head["current"]


def test_search_and_filters(container):
    svc = container.employees
    it = svc.search(departments=["Information Technology"])
    assert len(it) and set(it["department"]) == {"Information Technology"}
    assert set(svc.search(statuses=["Probation"])["employment_status"]) == {"Probation"}
    first = svc.dataframe().iloc[0]
    found = svc.search(first["employee_name"].split()[0].lower())
    assert first["employee_id"] in set(found["employee_id"])
    assert len(svc.search(first["employee_id"])) == 1
    assert svc.search("zzzz-no-match").empty


def test_find_in_text(container):
    emp = container.employees.get("EMP010")
    assert [e.employee_id for e in container.employees.find_in_text(f"Show {emp.full_name}'s attendance")] == ["EMP010"]
    assert [e.employee_id for e in container.employees.find_in_text("details for emp010 please")] == ["EMP010"]
    assert container.employees.find_in_text("How many employees are there?") == []


# --- Attendance --------------------------------------------------------------------
def test_reference_date(container):
    assert container.attendance.reference_date() == REF


def test_daily_summary_adds_up(container):
    s = container.attendance.daily_summary(REF)
    assert s.present + s.late + s.absent + s.on_leave == s.scheduled
    assert s.scheduled == container.employees.headcount()["current"]
    assert s.rate == attendance_rate(s.present, s.late, s.scheduled, s.on_leave)


def test_attendance_rate_formula():
    assert attendance_rate(40, 5, 50, 5) == 100.0
    assert attendance_rate(30, 6, 42, 2) == 90.0
    assert attendance_rate(0, 0, 3, 3) == 0.0
    assert attendance_rate(0, 0, 0, 0) == 0.0


def test_department_summary_matches_total(container):
    start = REF.replace(day=1)
    ds = container.attendance.department_summary(start, REF)
    total = container.attendance.summary(start, REF)
    assert ds["Scheduled"].sum() == total.scheduled
    assert ds["Late"].sum() == total.late
    assert ds["Absent"].sum() == total.absent


def test_department_filter(container):
    s_it = container.attendance.daily_summary(REF, "Information Technology")
    assert s_it.scheduled == len(container.employees.by_department("Information Technology"))


def test_trend_and_monthly(container):
    trend = container.attendance.daily_trend(dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    assert len(trend) == 21  # weekdays in November 2026
    monthly = container.attendance.monthly_overview()
    assert len(monthly) == 3
    assert monthly["Scheduled"].sum() == len(container.attendance.records())


def test_late_means_after_threshold(container):
    late = container.attendance.records(statuses=["Late"])
    assert (late["minutes_late"] > 15).all()
    assert (container.attendance.records(statuses=["Present"])["minutes_late"] == 0).all()


def test_employee_summary(container):
    es = container.attendance.employee_summary(dt.date(2026, 11, 1), dt.date(2026, 11, 30))
    assert es["Scheduled"].sum() == container.attendance.summary(dt.date(2026, 11, 1), dt.date(2026, 11, 30)).scheduled
    assert es["Attendance %"].between(0, 100).all()


def test_weekend_has_no_records(container):
    assert container.attendance.daily_summary(dt.date(2026, 12, 6)).scheduled == 0


# --- Leave ---------------------------------------------------------------------------
def test_leave_summary_counts(container):
    s = container.leave.summary()
    assert s["pending"] + s["approved"] + s["rejected"] == s["total"]


def test_on_leave_today_matches_attendance(container):
    on_leave = set(container.leave.on_leave(REF)["employee_id"])
    att = set(container.attendance.records(REF, REF, statuses=["On Leave"])["employee_id"])
    assert on_leave == att and len(on_leave) > 0


def test_leave_filters(container):
    df = container.leave.filter(statuses=["Pending"], leave_types=["Annual Leave"])
    assert set(df["status"]) <= {"Pending"} and set(df["leave_type"]) <= {"Annual Leave"}
    dec = container.leave.filter(start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31))
    assert ((dec["end_date"] >= "2026-12-01") & (dec["start_date"] <= "2026-12-31")).all()


def test_monthly_leave_days_equal_approved_days(container):
    ml = container.leave.monthly_leave_days()
    assert ml["days"].sum() == container.leave.summary()["approved_days"]


def test_demo_approve_and_reject(container):
    pending = container.leave.filter(statuses=["Pending"])
    first, second = pending.iloc[0]["leave_id"], pending.iloc[1]["leave_id"]
    before = container.leave.summary()
    assert container.leave.demo_approve(first).status.value == "Approved"
    assert container.leave.demo_reject(second, "No cover").reviewer_note == "No cover"
    after = container.leave.summary()
    assert after["pending"] == before["pending"] - 2
    assert after["approved"] == before["approved"] + 1
    with pytest.raises(LeaveActionError):
        container.leave.demo_approve(first)
    with pytest.raises(LeaveActionError):
        container.leave.demo_reject("LV9999")


# --- Dashboard -------------------------------------------------------------------------
def test_dashboard_kpis_consistent(container):
    k = container.dashboard.kpis()
    s = container.attendance.daily_summary(REF)
    assert k["total_employees"] == container.employees.headcount()["current"]
    assert k["present"] == s.present + s.late
    assert k["absent"] == s.absent and k["late"] == s.late and k["on_leave"] == s.on_leave
    assert k["attendance_rate"] == s.rate
    assert k["on_leave"] == container.leave.summary()["on_leave_today"]


def test_recent_activities(container):
    acts = container.dashboard.recent_activities(limit=5)
    assert 0 < len(acts) <= 5
    assert all(a.date <= REF for a in acts)
    assert [a.date for a in acts] == sorted([a.date for a in acts], reverse=True)
