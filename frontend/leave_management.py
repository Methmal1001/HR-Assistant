"""Leave Management page."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from frontend import charts
from frontend.components import (
    KPI, badge, card, card_title, demo_notice, empty_state, html, kpi_cards, page_header, person_rows, status_styler,
)
from frontend.state import get_services
from services.leave_service import LeaveActionError
from utils.formatters import esc, fmt_date


def _requests_table(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "Leave ID": df["leave_id"], "Employee": df["employee_name"], "Department": df["department"],
        "Type": df["leave_type"], "From": df["start_date"].dt.date, "To": df["end_date"].dt.date,
        "Days": df["days"], "Status": df["status"], "Applied": df["applied_on"].dt.date,
    })


def _review_panel(leave_id: str) -> None:
    svc = get_services()
    leave = svc.leave.dataframe().set_index("leave_id").loc[leave_id]
    html(
        f'<div class="hr-profile-head"><div><div class="hr-profile-name">{esc(leave["employee_name"])}</div>'
        f'<div class="hr-profile-role">{esc(leave["department"])} · {esc(leave["employee_id"])}</div>'
        f'<div style="margin-top:.3rem">{badge(leave["status"])}</div></div></div>'
        '<dl class="hr-dl">'
        f'<dt>Request</dt><dd>{esc(leave_id)}</dd>'
        f'<dt>Leave type</dt><dd>{esc(leave["leave_type"])}</dd>'
        f'<dt>Period</dt><dd>{esc(fmt_date(leave["start_date"]))} - {esc(fmt_date(leave["end_date"]))}</dd>'
        f'<dt>Working days</dt><dd>{leave["days"]:g}</dd>'
        f'<dt>Reason</dt><dd>{esc(leave["reason"] or "-")}</dd>'
        f'<dt>Applied on</dt><dd>{esc(fmt_date(leave["applied_on"]))}</dd>'
        f'<dt>Reviewed on</dt><dd>{esc(fmt_date(leave["reviewed_on"]) if pd.notna(leave["reviewed_on"]) else "-")}</dd>'
        f'<dt>Note</dt><dd>{esc(leave["reviewer_note"] if pd.notna(leave["reviewer_note"]) else "-")}</dd>'
        '</dl>'
    )
    if leave["status"] != "Pending":
        st.caption("Only pending requests can be reviewed.")
        return
    st.divider()
    if getattr(svc, "api", None) is not None:
        html('<div class="hr-card-sub"><b>Review in the HR system</b> - the connected HR API does not offer '
             'approve or reject yet, so pending requests are decided in the HR portal. This page shows the '
             'decision after the next data refresh.</div>')
        return
    html('<div class="hr-card-sub"><b>Demo review</b> - simulated only; nothing is sent to any HR system '
         'and the change is lost when the session ends.</div>')
    note = st.text_input("Reviewer note (optional)", key=f"lv_note_{leave_id}", max_chars=200)
    c1, c2 = st.columns(2)
    try:
        if c1.button("Approve (demo)", key=f"lv_ok_{leave_id}", type="primary", icon=":material/check:", width="stretch"):
            svc.leave.demo_approve(leave_id, note or None)
            st.toast(f"{leave_id} marked as approved (demonstration only).", icon=":material/check_circle:")
            st.rerun()
        if c2.button("Reject (demo)", key=f"lv_no_{leave_id}", icon=":material/close:", width="stretch"):
            svc.leave.demo_reject(leave_id, note or None)
            st.toast(f"{leave_id} marked as rejected (demonstration only).", icon=":material/cancel:")
            st.rerun()
    except LeaveActionError as exc:
        st.error(str(exc), icon=":material/error:")


def _requests_tab() -> None:
    svc = get_services()
    with card("lv_filters"):
        c1, c2, c3, c4 = st.columns([1.6, 1.2, 1.2, 1.2])
        query = c1.text_input("Search", placeholder="Employee, leave ID or reason...", key="lv_query",
                              icon=":material/search:")
        statuses = c2.multiselect("Status", ["Pending", "Approved", "Rejected"], key="lv_status", placeholder="All")
        types = c3.multiselect("Leave type", svc.leave.leave_types(), key="lv_types", placeholder="All")
        depts = c4.multiselect("Department", svc.employees.departments(), key="lv_depts", placeholder="All")
    df = svc.leave.filter(statuses=statuses, leave_types=types, departments=depts, query=query)

    left, right = st.columns([1.85, 1], gap="medium")
    with left, card("lv_table"):
        card_title("Leave History", f"{len(df)} request(s) · newest first · select a row to review")
        if df.empty:
            empty_state("No leave requests match these filters.", "event_busy")
            selected = None
        else:
            view = _requests_table(df)
            event = st.dataframe(
                status_styler(view), hide_index=True, width="stretch", height=480, on_select="rerun",
                selection_mode="single-row", key="lv_grid",
                column_config={"From": st.column_config.DateColumn(format="DD MMM YYYY"),
                               "To": st.column_config.DateColumn(format="DD MMM YYYY"),
                               "Applied": st.column_config.DateColumn(format="DD MMM YYYY"),
                               "Days": st.column_config.NumberColumn(format="%g")},
            )
            rows = event.selection.rows if event and event.selection else []
            selected = view.iloc[rows[0]]["Leave ID"] if rows else None
    with right, card("lv_review"):
        card_title("Request Details")
        if selected:
            _review_panel(selected)
        else:
            pending = svc.leave.filter(statuses=["Pending"])
            empty_state(f"Select a request to view details. {len(pending)} request(s) are pending review.",
                        "touch_app")


def _current_tab() -> None:
    svc = get_services()
    ref = svc.leave.reference_date
    c1, c2 = st.columns(2, gap="medium")
    with c1, card("lv_today"):
        on_leave = svc.leave.on_leave(ref)
        card_title("On Leave Today", f"{fmt_date(ref, long=True)} · {len(on_leave)} employee(s)")
        if on_leave.empty:
            empty_state("Nobody is on approved leave today.", "event_available")
        else:
            person_rows([(r.employee_name, f"{r.department} · {r.leave_type} · until {r.end_date:%d %b}",
                          badge("Approved")) for r in on_leave.itertuples()])
    with c2, card("lv_upcoming"):
        up = svc.leave.upcoming(30)
        card_title("Upcoming Leave (next 30 days)", f"{len(up)} approved or pending request(s)")
        if up.empty:
            empty_state("No upcoming leave.", "event_available")
        else:
            person_rows([(r.employee_name, f"{r.leave_type} · {r.start_date:%d %b} - {r.end_date:%d %b} · {r.days:g}d",
                          badge(r.status)) for r in up.head(10).itertuples()])


def _analytics_tab() -> None:
    svc = get_services()
    c1, c2 = st.columns(2, gap="medium")
    with c1, card("lv_types_chart"):
        card_title("Leave Type Distribution", "All requests · count and working days requested")
        charts.show(charts.leave_type_bars(svc.leave.type_distribution(), height=280), "lv_types")
    with c2, card("lv_dept_chart"):
        card_title("Requests by Department", "Stacked by request status")
        charts.show(charts.leave_status_by_department(svc.leave.status_by_department(), height=280), "lv_dept")
    with card("lv_month_chart"):
        card_title("Monthly Leave Statistics", "Approved leave days per month, by leave type")
        ml = svc.leave.monthly_leave_days()
        if ml.empty:
            empty_state("No approved leave.")
        else:
            charts.show(charts.leave_monthly(ml, svc.leave.leave_types(), height=300), "lv_monthly")


def render_leave() -> None:
    svc = get_services()
    s = svc.leave.summary()
    page_header("Leave Management", "Leave requests, approvals and leave analytics", "beach_access",
                svc.attendance.as_of())
    if getattr(svc, "api", None) is None:
        demo_notice("Approve / reject actions on this page are demonstration features. They only change this "
                    "browser session's copy of the sample data and are not real company operations.")
    kpi_cards([
        KPI("Total Requests", str(s["total"]), f"{s['approved_days']:g} approved leave days", "assignment", "blue"),
        KPI("Pending", str(s["pending"]), "Awaiting review", "pending_actions", "amber"),
        KPI("Approved", str(s["approved"]), "", "check_circle", "green"),
        KPI("Rejected", str(s["rejected"]), "", "cancel", "red"),
        KPI("On Leave Today", str(s["on_leave_today"]), fmt_date(svc.leave.reference_date), "beach_access", "violet"),
    ])
    t1, t2, t3 = st.tabs([":material/list_alt: Requests", ":material/event: Current & Upcoming",
                          ":material/insights: Analytics"])
    with t1:
        _requests_tab()
    with t2:
        _current_tab()
    with t3:
        _analytics_tab()
