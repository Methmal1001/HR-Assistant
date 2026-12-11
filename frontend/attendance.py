"""Attendance Management page."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from config.constants import ATTENDANCE_RATE_DEFINITION, ATTENDANCE_STATUS_ORDER
from frontend import charts
from frontend.components import KPI, card, card_title, empty_state, html, kpi_cards, page_header, status_styler
from frontend.state import get_services
from utils.formatters import fmt_date, fmt_pct, fmt_time

ALL = "All departments"


def _register_table(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "ID": df["employee_id"], "Employee": df["employee_name"], "Department": df["department"],
        "Designation": df["designation"], "Status": df["status"],
        "Check-in": df["check_in"].map(fmt_time), "Check-out": df["check_out"].map(fmt_time),
        "Hours": df["work_hours"], "Min. late": df["minutes_late"],
    })


def _daily_tab(day: dt.date, dept: str | None) -> None:
    svc = get_services()
    df = svc.attendance.records(day, day, department=dept)
    c1, c2 = st.columns([1.7, 1], gap="medium")
    with c1, card("att_register"):
        card_title("Daily Attendance Register", f"{fmt_date(day, long=True)} · {dept or ALL}")
        if df.empty:
            empty_state("No attendance records for this date (weekend or outside the data range).", "event_busy")
        else:
            statuses = st.pills("Status", ATTENDANCE_STATUS_ORDER, selection_mode="multi", key="att_status_pills",
                                label_visibility="collapsed")
            view = _register_table(df[df["status"].isin(statuses)] if statuses else df)
            st.dataframe(status_styler(view), hide_index=True, width="stretch", height=430,
                         column_config={"Hours": st.column_config.NumberColumn(format="%.2f")})
    with c2, card("att_dept"):
        card_title("By Department", "Attendance rate on the selected day")
        ds = svc.attendance.department_summary(day, day)
        if ds.empty:
            empty_state("No data.")
        else:
            charts.show(charts.department_rate_bars(ds, height=300), "att_dept_rate")
            html(f'<div class="hr-footnote">{ATTENDANCE_RATE_DEFINITION}</div>')


def _trend_tab(dept: str | None) -> None:
    svc = get_services()
    dmin, dmax = svc.attendance.date_range()
    with card("att_trend"):
        c1, c2 = st.columns([2, 1])
        with c1:
            card_title("Attendance Trend", f"Daily attendance rate and status mix · {dept or ALL}")
        with c2:
            rng = st.date_input("Period", value=(max(dmin, dmax - dt.timedelta(days=30)), dmax),
                                min_value=dmin, max_value=dmax, key="att_trend_range", format="DD/MM/YYYY",
                                label_visibility="collapsed")
        if not isinstance(rng, (tuple, list)) or len(rng) != 2:
            st.info("Select a start and end date.", icon=":material/date_range:")
            return
        start, end = rng
        trend = svc.attendance.daily_trend(start, end, dept)
        if trend.empty:
            empty_state("No attendance data in this period.")
            return
        charts.show(charts.rate_line(trend, height=260), "att_rate_line")
        charts.show(charts.attendance_stacked(trend, height=300), "att_trend_stack")
        s = svc.attendance.summary(start, end, dept)
        html(f'<div class="hr-footnote">{s.working_days} working days · {s.present} on time · {s.late} late · '
             f'{s.absent} absent · {s.on_leave} on leave · overall rate <b>{fmt_pct(s.rate)}</b></div>')


def _history_tab(dept: str | None) -> None:
    svc = get_services()
    emps = svc.employees.current()
    if dept:
        emps = emps[emps["department"] == dept]
    if emps.empty:
        empty_state("No employees in this department.")
        return
    dmin, dmax = svc.attendance.date_range()
    with card("att_hist"):
        c1, c2 = st.columns([1.4, 1])
        options = emps["employee_id"].tolist()
        labels = dict(zip(emps["employee_id"], emps["employee_name"] + " · " + emps["employee_id"]))
        emp_id = c1.selectbox("Employee", options, format_func=lambda e: labels[e], key="att_hist_emp")
        rng = c2.date_input("Period", value=(max(dmin, dmax - dt.timedelta(days=45)), dmax), min_value=dmin,
                            max_value=dmax, key="att_hist_range", format="DD/MM/YYYY")
        if not isinstance(rng, (tuple, list)) or len(rng) != 2:
            st.info("Select a start and end date.", icon=":material/date_range:")
            return
        start, end = rng
        hist = svc.attendance.records(start, end, employee_id=emp_id)
        s = svc.attendance.summary(start, end, employee_id=emp_id)
        kpi_cards([
            KPI("Days Recorded", str(s.scheduled), f"{fmt_date(start)} - {fmt_date(end)}", "event_note", "blue"),
            KPI("On Time", str(s.present), "", "how_to_reg", "green"),
            KPI("Late", str(s.late), f"avg {int(hist[hist['status'] == 'Late']['minutes_late'].mean() or 0)} min late" if s.late else "", "schedule", "amber"),
            KPI("Absent", str(s.absent), "", "person_off", "red"),
            KPI("Attendance Rate", fmt_pct(s.rate), f"{s.on_leave} leave day(s) excluded", "percent", "teal"),
        ])
        if hist.empty:
            empty_state("No records for this employee in the selected period.")
            return
        card_title("Check-in Times", "Each dot is one working day")
        charts.show(charts.checkin_scatter(hist, height=270), "att_checkin")
        view = _register_table(hist).drop(columns=["ID", "Employee", "Department", "Designation"])
        view.insert(0, "Date", hist["date"].dt.date)
        st.dataframe(status_styler(view), hide_index=True, width="stretch", height=300,
                     column_config={"Date": st.column_config.DateColumn(format="ddd DD MMM YYYY"),
                                    "Hours": st.column_config.NumberColumn(format="%.2f")})


def render_attendance() -> None:
    svc = get_services()
    ref = svc.attendance.reference_date()
    dmin, dmax = svc.attendance.date_range()
    page_header("Attendance Management", "Daily attendance, trends and employee attendance history",
                "event_available", svc.attendance.as_of())

    if not svc.attendance.has_data:
        empty_state("No attendance data is available.", "event_busy")
        return

    with card("att_filters"):
        c1, c2, c3 = st.columns([1, 1.3, 2])
        day = c1.date_input("Date", value=ref, min_value=dmin, max_value=dmax, key="att_day", format="DD/MM/YYYY")
        dept_choice = c2.selectbox("Department", [ALL] + svc.employees.departments(), key="att_dept")
        dept = None if dept_choice == ALL else dept_choice
        with c3:
            html(f'<div class="hr-footnote" style="margin-top:1.9rem">Data available from {fmt_date(dmin)} to '
                 f'{fmt_date(dmax)} (weekdays). Late = check-in after 08:45.</div>')

    s = svc.attendance.daily_summary(day, dept)
    kpi_cards([
        KPI("Scheduled", str(s.scheduled), fmt_date(day, long=True), "groups", "blue"),
        KPI("Present", str(s.attended), f"{s.present} on time · {s.late} late", "how_to_reg", "green"),
        KPI("Absent", str(s.absent),
            f"{s.not_checked_in} not checked in yet" if s.not_checked_in else "Unplanned absence",
            "person_off", "red"),
        KPI("Late Arrivals", str(s.late), "Checked in after 08:45", "schedule", "amber"),
        KPI("On Leave", str(s.on_leave), "Approved leave", "beach_access", "violet"),
        KPI("Attendance Rate", fmt_pct(s.rate), "Excludes approved leave", "percent", "teal"),
    ])

    labels = [":material/today: Daily Attendance", ":material/trending_up: Trends",
              ":material/person_search: Employee History"]
    can_add = getattr(svc, "actions", None) is not None  # HR API mode: manual entries are saved there
    if can_add:
        labels.append(":material/more_time: Add Manual Entry")
    tabs = st.tabs(labels)
    with tabs[0]:
        _daily_tab(day, dept)
    with tabs[1]:
        _trend_tab(dept)
    with tabs[2]:
        _history_tab(dept)
    if can_add:
        from frontend.attendance_entry import render_entry_tab

        with tabs[3]:
            render_entry_tab()
