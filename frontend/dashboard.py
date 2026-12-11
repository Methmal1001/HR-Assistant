"""Dashboard page."""

from __future__ import annotations

import streamlit as st

from frontend import charts, nav
from frontend.components import (
    KPI, badge, card, card_title, delta_html, empty_state, html, icon, kpi_cards, page_header, person_rows,
)
from frontend.state import get_services
from utils.formatters import esc, fmt_date, fmt_month, fmt_pct
from utils.helpers import month_bounds

ACTIVITY_STYLE = {
    "leave_applied": ("edit_calendar", "var(--hr-accent-soft)", "var(--hr-accent)"),
    "leave_approved": ("check_circle", "var(--hr-good-soft)", "var(--hr-good-text)"),
    "leave_rejected": ("cancel", "var(--hr-bad-soft)", "var(--hr-bad-text)"),
    "joined": ("person_add", "var(--hr-violet-soft)", "var(--hr-violet-text)"),
}


def render_dashboard() -> None:
    svc = get_services()
    k = svc.dashboard.kpis()
    today = k["date"]
    prev = k["previous"]

    page_header("HR Dashboard", f"Workforce overview for {svc.settings.company_name}", "space_dashboard", svc.attendance.as_of())

    kpi_cards([
        KPI("Total Employees", f"{k['total_employees']}", "Current workforce (excl. resigned)", "groups", "blue"),
        KPI("Present Today", f"{k['present']}",
            f"{k['present_on_time']} on time · {k['late']} late"
            + (f" · {k['not_checked_in']} not checked in yet" if k.get("not_checked_in") else ""),
            "how_to_reg", "green"),
        KPI("Absent Today", f"{k['absent']}",
            delta_html(k["absent"], prev.absent if prev else None, higher_is_better=False), "person_off", "red"),
        KPI("Late Arrivals", f"{k['late']}",
            delta_html(k["late"], prev.late if prev else None, higher_is_better=False), "schedule", "amber"),
        KPI("On Leave Today", f"{k['on_leave']}", f"{k['pending_leave']} requests pending review",
            "beach_access", "violet"),
        KPI("Attendance Rate", fmt_pct(k["attendance_rate"]),
            delta_html(k["attendance_rate"], prev.rate if prev else None, suffix=" pts"), "percent", "teal"),
    ])

    col1, col2 = st.columns([1.75, 1], gap="medium")
    with col1, card("monthly"):
        months = svc.attendance.available_months()
        top_l, top_r = st.columns([1.6, 1])
        with top_l:
            card_title("Monthly Attendance Overview", "Daily attendance status counts for the selected month")
        with top_r:
            choice = st.selectbox("Month", months, index=len(months) - 1, format_func=lambda ym: fmt_month(*ym),
                                  label_visibility="collapsed", key="dash_month") if months else None
        if choice:
            start, end = month_bounds(*choice)
            trend = svc.attendance.daily_trend(start, end)
            charts.show(charts.attendance_stacked(trend, height=320), "dash_monthly")
            s = svc.attendance.summary(start, end)
            html(f'<div class="hr-footnote">{s.working_days} working days · {s.late} late arrivals · '
                 f'{s.absent} absences · {s.on_leave} leave days · attendance rate <b>{fmt_pct(s.rate)}</b></div>')
        else:
            empty_state("No attendance data available.")

    with col2, card("status"):
        card_title("Attendance Status - Today", fmt_date(today, long=True))
        s = svc.attendance.daily_summary(today)
        charts.show(charts.status_bars({"Present": s.present, "Late": s.late, "Absent": s.absent,
                                        "On Leave": s.on_leave, "Not Checked In": s.not_checked_in},
                                       height=215), "dash_status")
        absent = svc.attendance.records(today, today, statuses=["Absent"])
        if len(absent):
            html('<div class="hr-card-sub" style="margin-top:.4rem"><b>Absent today</b></div>')
            person_rows([(r.employee_name, f"{r.department} · {r.employee_id}", badge("Absent"))
                         for r in absent.itertuples()][:4])

    col3, col4 = st.columns(2, gap="medium")
    with col3, card("departments"):
        card_title("Department-wise Employee Distribution", "Current employees per department")
        charts.show(charts.department_bars(svc.employees.department_distribution(), height=300), "dash_dept")

    with col4, card("leave"):
        card_title("Monthly Leave Statistics", "Approved leave days per month, by leave type")
        ml = svc.leave.monthly_leave_days()
        if ml.empty:
            empty_state("No approved leave recorded.")
        else:
            charts.show(charts.leave_monthly(ml, svc.leave.leave_types(), height=300), "dash_leave")

    col5, col6 = st.columns([1.4, 1], gap="medium")
    with col5, card("activity"):
        card_title("Recent HR Activities", "Latest leave applications, decisions and new joiners")
        acts = svc.dashboard.recent_activities(limit=7)
        if not acts:
            empty_state("No recent activity.")
        else:
            items = []
            for a in acts:
                ic, bg, fg = ACTIVITY_STYLE.get(a.kind, ("info", "var(--hr-neutral-soft)", "var(--hr-muted)"))
                items.append(
                    f'<li><div class="hr-feed-icon" style="background:{bg};color:{fg}">{icon(ic)}</div>'
                    f'<div><div class="hr-feed-title">{esc(a.title)}</div>'
                    f'<div class="hr-feed-detail">{esc(a.detail)}</div></div>'
                    f'<div class="hr-feed-date">{esc(fmt_date(a.date))}</div></li>'
                )
            html(f'<ul class="hr-feed">{"".join(items)}</ul>')

    with col6, card("attention"):
        card_title("Needs Attention")
        pending = svc.leave.filter(statuses=["Pending"]).sort_values("start_date").head(4)
        late = svc.attendance.top_late(today.replace(day=1), today, limit=3)
        html(f'<div class="hr-card-sub"><b>{k["pending_leave"]} pending leave requests</b> - earliest start dates</div>')
        person_rows([(r.employee_name, f"{r.leave_type} · from {r.start_date:%d %b} · {r.days:g}d", badge("Pending"))
                     for r in pending.itertuples()])
        if len(late):
            html('<div class="hr-card-sub" style="margin-top:.7rem"><b>Most late arrivals this month</b></div>')
            person_rows([(r.employee_name, f"{r.department} · avg {r.avg_minutes_late} min late",
                          f'<span class="hr-badge warn">{r.late_days} days</span>') for r in late.itertuples()])
        nav.link("leave", "Review leave requests")
