"""Employee Management page."""

from __future__ import annotations

import streamlit as st

from frontend.components import (
    KPI, badge, card, card_title, empty_state, html, kpi_cards, page_header, status_styler,
)
from frontend.state import get_services
from utils.formatters import esc, fmt_date, fmt_pct, tenure
from utils.helpers import initials


def _detail_panel(employee_id: str) -> None:
    svc = get_services()
    emp = svc.employees.get(employee_id)
    if emp is None:
        empty_state("Employee not found.", "person_search")
        return
    ref = svc.attendance.reference_date()
    manager = svc.employees.get(emp.manager_id) if emp.manager_id else None
    html(
        f'<div class="hr-profile-head"><div class="hr-profile-avatar">{esc(initials(emp.full_name))}</div>'
        f'<div><div class="hr-profile-name">{esc(emp.full_name)}</div>'
        f'<div class="hr-profile-role">{esc(emp.designation)} · {esc(emp.department)}</div>'
        f'<div style="margin-top:.3rem">{badge(emp.employment_status.value)}</div></div></div>'
    )
    html(
        '<dl class="hr-dl">'
        f'<dt>Employee ID</dt><dd>{esc(emp.employee_id)}</dd>'
        f'<dt>Email</dt><dd>{esc(emp.email)}</dd>'
        f'<dt>Contact</dt><dd>{esc(emp.phone)}</dd>'
        f'<dt>Joining date</dt><dd>{esc(fmt_date(emp.joining_date))} ({esc(tenure(emp.joining_date, ref))})</dd>'
        f'<dt>Reports to</dt><dd>{esc(manager.full_name if manager else "- (department head)")}</dd>'
        f'<dt>Location</dt><dd>{esc(emp.work_location)}</dd>'
        '</dl>'
    )
    if not emp.is_current:
        st.caption("Former employee - no current attendance records.")
        return
    start = ref.replace(day=1)
    s = svc.attendance.summary(start, ref, employee_id=employee_id)
    html(
        f'<div class="hr-card-sub" style="margin-top:.9rem"><b>Attendance this month</b> '
        f'({esc(fmt_date(start))} - {esc(fmt_date(ref))})</div>'
        '<div class="hr-mini-stats">'
        f'<div class="hr-mini-stat"><b>{s.present}</b><span>On time</span></div>'
        f'<div class="hr-mini-stat"><b>{s.late}</b><span>Late</span></div>'
        f'<div class="hr-mini-stat"><b>{s.absent}</b><span>Absent</span></div>'
        f'<div class="hr-mini-stat"><b>{fmt_pct(s.rate, 0)}</b><span>Rate</span></div>'
        '</div>'
    )
    leaves = svc.leave.filter(employee_id=employee_id).head(5)
    if len(leaves):
        html('<div class="hr-card-sub" style="margin-top:.6rem"><b>Recent leave requests</b></div>')
        rows = "".join(
            f'<div class="hr-row"><div class="hr-row-main"><div class="hr-row-title">{esc(r.leave_type)}</div>'
            f'<div class="hr-row-sub">{r.start_date:%d %b %Y} - {r.end_date:%d %b %Y} · {r.days:g} day(s)</div></div>'
            f'{badge(r.status)}</div>'
            for r in leaves.itertuples()
        )
        html(rows)


def render_employees() -> None:
    svc = get_services()
    head = svc.employees.headcount()
    page_header("Employee Management", "Search the employee directory and view employee details", "badge",
                svc.attendance.reference_date())

    kpi_cards([
        KPI("Current Employees", str(head["current"]), f"{head['total_records']} records incl. former", "groups", "blue"),
        KPI("Active", str(head["by_status"].get("Active", 0)), "Permanent staff", "verified_user", "green"),
        KPI("On Probation", str(head["by_status"].get("Probation", 0)), "Recently joined", "hourglass_top", "amber"),
        KPI("Contract", str(head["by_status"].get("Contract", 0)), "Fixed-term staff", "contract", "violet"),
        KPI("Departments", str(len(svc.employees.departments())), "Organisational units", "account_tree", "teal"),
    ])

    with card("emp_filters"):
        c1, c2, c3 = st.columns([2, 1.4, 1.2])
        query = c1.text_input("Search", placeholder="Name, ID, designation, email or phone...",
                              key="emp_query", icon=":material/search:")
        depts = c2.multiselect("Department", svc.employees.departments(), key="emp_depts", placeholder="All departments")
        statuses = c3.multiselect("Employment status", svc.employees.statuses(), key="emp_status",
                                  placeholder="All statuses")

    df = svc.employees.search(query, depts, statuses)
    left, right = st.columns([1.85, 1], gap="medium")
    with left, card("emp_table"):
        card_title("Employee Directory", f"{len(df)} employee(s) match · select a row to view details")
        if df.empty:
            empty_state("No employees match your search. Try clearing a filter.", "person_search")
            selected_id = None
        else:
            view = df[["employee_id", "employee_name", "department", "designation", "email", "phone",
                       "employment_status", "joining_date"]].rename(columns={
                "employee_id": "ID", "employee_name": "Name", "department": "Department",
                "designation": "Designation", "email": "Email", "phone": "Contact",
                "employment_status": "Status", "joining_date": "Joined"})
            event = st.dataframe(
                status_styler(view), hide_index=True, width="stretch", height=520,
                on_select="rerun", selection_mode="single-row", key="emp_grid",
                column_config={
                    "ID": st.column_config.TextColumn(width="small"),
                    "Joined": st.column_config.DateColumn(format="DD MMM YYYY"),
                    "Email": st.column_config.TextColumn(width="medium"),
                },
            )
            rows = event.selection.rows if event and event.selection else []
            selected_id = view.iloc[rows[0]]["ID"] if rows else view.iloc[0]["ID"]
            st.download_button("Export list (CSV)", view.to_csv(index=False).encode("utf-8"),
                               file_name="employee_directory.csv", mime="text/csv", icon=":material/download:")

    with right, card("emp_detail"):
        card_title("Employee Details")
        if selected_id:
            _detail_panel(selected_id)
        else:
            empty_state("Select an employee to see details.", "person")
