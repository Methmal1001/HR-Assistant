"""Reports & Analytics page."""

from __future__ import annotations

import datetime as dt
import logging

import streamlit as st

from frontend import charts
from frontend.components import KPI, card, card_title, empty_state, html, kpi_cards, page_header, status_styler
from frontend.state import get_services
from services.report_service import REPORT_DESCRIPTIONS, ReportError, ReportRequest, ReportType
from utils.formatters import esc, fmt_datetime, fmt_month
from utils.helpers import month_bounds

logger = logging.getLogger(__name__)
ALL = "All departments"
PREVIEW_KEY = "report_preview"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _parameters(rtype: ReportType) -> ReportRequest | None:
    svc = get_services()
    dmin, dmax = svc.attendance.date_range()
    depts = [ALL] + svc.employees.departments()
    c1, c2, c3 = st.columns(3)
    dept = None
    employee_id = None
    statuses = None

    if rtype == ReportType.DAILY:
        day = c1.date_input("Date", value=dmax, min_value=dmin, max_value=dmax, key="rp_day", format="DD/MM/YYYY")
        start = end = day
    elif rtype == ReportType.MONTHLY:
        months = svc.attendance.available_months()
        ym = c1.selectbox("Month", months, index=len(months) - 1, format_func=lambda m: fmt_month(*m), key="rp_month")
        start, end = month_bounds(*ym)
        start, end = max(start, dmin), min(end, dmax)
    elif rtype == ReportType.LEAVE:
        rng = c1.date_input("Leave period (overlapping)", value=(dt.date(dmax.year, 1, 1), dt.date(dmax.year, 12, 31)),
                            key="rp_leave_range", format="DD/MM/YYYY")
        if not isinstance(rng, (tuple, list)) or len(rng) != 2:
            st.info("Select a start and end date.", icon=":material/date_range:")
            return None
        start, end = rng
        statuses = c3.multiselect("Status", ["Pending", "Approved", "Rejected"], key="rp_leave_status",
                                  placeholder="All statuses") or None
    else:
        rng = c1.date_input("Date range", value=(dmax.replace(day=1), dmax), min_value=dmin, max_value=dmax,
                            key=f"rp_range_{rtype.name}", format="DD/MM/YYYY")
        if not isinstance(rng, (tuple, list)) or len(rng) != 2:
            st.info("Select a start and end date.", icon=":material/date_range:")
            return None
        start, end = rng

    if rtype == ReportType.EMPLOYEE:
        emps = svc.employees.current()
        labels = dict(zip(emps["employee_id"], emps["employee_name"] + " · " + emps["employee_id"]))
        employee_id = c2.selectbox("Employee", list(labels), format_func=lambda e: labels[e], key="rp_emp")
    else:
        choice = c2.selectbox("Department", depts, key=f"rp_dept_{rtype.name}")
        dept = None if choice == ALL else choice
    return ReportRequest(rtype, start, end, department=dept, employee_id=employee_id, leave_statuses=statuses)


def _overview() -> None:
    svc = get_services()
    ref = svc.attendance.reference_date()
    start = ref.replace(day=1)
    s = svc.attendance.summary(start, ref)
    ls = svc.leave.summary()
    kpi_cards([
        KPI("Month-to-date Attendance", f"{s.rate:.1f}%", f"{fmt_month(ref.year, ref.month)} · {s.working_days} days",
            "percent", "teal"),
        KPI("Late Instances (MTD)", str(s.late), "Check-ins after 08:45", "schedule", "amber"),
        KPI("Absences (MTD)", str(s.absent), "Unplanned", "person_off", "red"),
        KPI("Approved Leave Days", f"{ls['approved_days']:g}", "All approved requests", "beach_access", "violet"),
    ])
    c1, c2 = st.columns(2, gap="medium")
    with c1, card("rp_monthly"):
        card_title("Attendance Rate by Month", "All departments")
        mo = svc.attendance.monthly_overview()
        if mo.empty:
            empty_state("No data.")
        else:
            mo = mo.rename(columns={"month": "date"})
            charts.show(charts.rate_line(mo, height=260, name="Monthly attendance rate", daily=False), "rp_month_rate")
    with c2, card("rp_dept"):
        card_title("Department Attendance (month to date)", f"{fmt_month(ref.year, ref.month)}")
        charts.show(charts.department_rate_bars(svc.attendance.department_summary(start, ref), height=260), "rp_dept_rate")


def render_reports() -> None:
    svc = get_services()
    page_header("Reports & Analytics", "Generate, preview and export HR reports to Excel", "analytics",
                svc.attendance.as_of())

    _overview()

    with card("rp_builder"):
        card_title("Report Builder", "Choose a report, set the filters, preview it, then download as Excel")
        rtype = st.selectbox("Report type", list(ReportType), format_func=lambda r: r.value, key="rp_type")
        st.caption(REPORT_DESCRIPTIONS[rtype])
        request = _parameters(rtype)
        generate = st.button("Generate preview", type="primary", icon=":material/play_arrow:",
                             disabled=request is None)
        if generate and request is not None:
            try:
                with st.spinner("Generating report..."):
                    report = svc.reports.generate(request)
                    content = svc.reports.to_excel(report)
                st.session_state[PREVIEW_KEY] = (report, content)
                st.toast("Report generated.", icon=":material/check_circle:")
            except ReportError as exc:
                st.session_state.pop(PREVIEW_KEY, None)
                st.error(str(exc), icon=":material/error:")
            except Exception:  # noqa: BLE001
                logger.exception("Report generation failed")
                st.session_state.pop(PREVIEW_KEY, None)
                st.error("The report could not be generated because of an unexpected error. It has been logged.",
                         icon=":material/error:")

    preview = st.session_state.get(PREVIEW_KEY)
    if not preview:
        return
    report, content = preview
    with card("rp_preview"):
        c1, c2, c3 = st.columns([3, 1.2, 1.2])
        with c1:
            card_title(report.title, report.subtitle)
        with c2:
            st.download_button("Download Excel", data=content, file_name=report.filename, mime=XLSX_MIME,
                               type="primary", icon=":material/download:", width="stretch")
        with c3:
            if st.button("Save to exports/", icon=":material/save:", width="stretch"):
                try:
                    path = svc.reports.save(report, svc.settings.export_dir)
                    st.toast(f"Saved {path.name} to the exports folder.", icon=":material/check_circle:")
                except OSError as exc:
                    st.error(f"Could not save the file: {exc}", icon=":material/error:")
        for note in report.notes:
            st.warning(note, icon=":material/info:")
        items = "".join(
            f'<div class="hr-mini-stat"><b>{esc(v)}</b><span>{esc(k)}</span></div>' for k, v in report.summary.items()
        )
        html(f'<div class="hr-mini-stats" style="grid-template-columns:repeat(auto-fit,minmax(130px,1fr))">{items}</div>')
        st.caption(f"Preview · {report.row_count} row(s) · generated {fmt_datetime(report.generated_at)} · "
                   "demonstration data")
        if report.data.empty:
            empty_state("The report has no rows for these filters.")
        else:
            config = {c: st.column_config.NumberColumn(format="%.1f%%") for c in report.percent_columns}
            st.dataframe(status_styler(report.data), hide_index=True, width="stretch", height=420,
                         column_config=config)
