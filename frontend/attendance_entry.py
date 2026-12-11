"""Attendance page tab: add a manual attendance record to the HR system (HR API mode only).

Same rules as the AI chat action: the HR API checks the entry first (preview, nothing saved), the user sees what
will be stored, and only **Save to HR system** writes it (POST /api/attendance, audited under the user's account).
"""

from __future__ import annotations

import datetime as dt

import streamlit as st

from frontend.components import card, card_title, esc, html
from frontend.state import end_session, get_services, reload_services
from repositories.api_repository import HRApiError, SessionExpiredError
from services.hr_api_service import AttendanceEntry, ValidationFailedError

PREVIEW_KEY = "att_entry_preview"  # (AttendanceEntry, AttendancePreview)
MAX_AGE_DAYS = 90  # the HR API refuses older dates


def _preview_card(preview) -> None:
    tone = "warn" if preview.ok else "bad"
    label = "Checked by the HR system - not saved yet" if preview.ok else "Not accepted by the HR system"
    rows = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in preview.rows())
    errors = "".join(f"<li>{esc(e)}</li>" for e in preview.errors)
    html(f'<div class="hr-action {tone}"><div class="hr-action-head"><span class="msr">fact_check</span>'
         f'<b>Manual attendance entry</b><span class="hr-action-status">{esc(label)}</span></div>'
         f'<table class="hr-action-table">{rows}</table>'
         + (f'<ul class="hr-action-errors">{errors}</ul>' if errors else "") + '</div>')


def _save(entry: AttendanceEntry) -> None:
    svc = get_services()
    st.session_state.pop(PREVIEW_KEY, None)  # one use only
    try:
        record = svc.actions.save(entry)
    except SessionExpiredError as exc:
        end_session(str(exc))
        return
    except ValidationFailedError as exc:
        st.session_state["att_entry_result"] = ("error", "Not saved: " + ("; ".join(exc.errors) or str(exc)))
        return
    except HRApiError as exc:
        st.session_state["att_entry_result"] = ("error", f"Not saved: {exc}")
        return
    emp = record.get("employee") or {}
    st.session_state["att_entry_result"] = (
        "success", f"Saved attendance record #{record.get('id')} for {emp.get('name', entry.employee)} "
                   f"({emp.get('code', '')}) on {dt.date.fromisoformat(record['attendanceDate']):%d %b %Y} - "
                   f"status {record.get('status')}.")
    reload_services()


def render_entry_tab() -> None:
    svc = get_services()
    today = dt.date.today()
    result = st.session_state.pop("att_entry_result", None)
    if result:
        (st.success if result[0] == "success" else st.error)(
            result[1], icon=":material/check_circle:" if result[0] == "success" else ":material/error:")

    emps = svc.employees.current()
    options = emps["employee_id"].tolist()
    labels = dict(zip(emps["employee_id"], emps["employee_name"] + " · " + emps["employee_id"] + " · "
                      + emps["department"]))
    c1, c2 = st.columns([1.15, 1], gap="medium")
    with c1, card("att_entry_form"):
        card_title("Add Manual Attendance", "Saved to the HR system after it checks the entry")
        with st.form("att_entry", border=False, enter_to_submit=False):
            emp_id = st.selectbox("Employee", options, format_func=lambda e: labels[e], index=None,
                                  placeholder="Search by name or code", key="att_entry_emp")
            day = st.date_input("Date", value=today, min_value=today - dt.timedelta(days=MAX_AGE_DAYS),
                                max_value=today, format="DD/MM/YYYY", key="att_entry_day")
            t1, t2 = st.columns(2)
            cin = t1.time_input("Clock-in", value=None, step=300, key="att_entry_in")
            cout = t2.time_input("Clock-out", value=None, step=300, key="att_entry_out")
            remarks = st.text_input("Remarks (optional)", max_chars=300, key="att_entry_remarks",
                                    placeholder="e.g. Fingerprint device was down")
            checked = st.form_submit_button("Check entry", icon=":material/fact_check:", type="primary")
        if checked:
            if not emp_id:
                st.warning("Select an employee.", icon=":material/person_search:")
            elif cin is None and cout is None:
                st.warning("Enter a clock-in and/or clock-out time.", icon=":material/schedule:")
            else:
                entry = AttendanceEntry(emp_id, day, cin, cout, remarks.strip() or None)
                try:
                    with st.spinner("Checking with the HR system..."):
                        st.session_state[PREVIEW_KEY] = (entry, svc.api.preview_attendance(entry))
                except SessionExpiredError:
                    raise
                except HRApiError as exc:
                    st.session_state.pop(PREVIEW_KEY, None)
                    st.error(f"The HR system could not check the entry: {exc}", icon=":material/cloud_off:")
    with c2, card("att_entry_preview"):
        card_title("Preview", "Exactly what will be stored")
        pending = st.session_state.get(PREVIEW_KEY)
        if not pending:
            html('<div class="hr-footnote">Fill in the form and click <b>Check entry</b>. The HR system applies its '
                 'rules (no future dates, not older than 90 days, out-time after in-time, one record per employee '
                 'and day) and works out the status. Nothing is saved until you click <b>Save to HR system</b>.'
                 '</div>')
            return
        entry, preview = pending
        _preview_card(preview)
        b1, b2 = st.columns(2)
        if preview.ok:
            b1.button("Save to HR system", key="att_entry_save", type="primary", icon=":material/save:",
                      on_click=_save, args=(entry,), width="stretch")
        b2.button("Discard", key="att_entry_discard", icon=":material/close:",
                  on_click=lambda: st.session_state.pop(PREVIEW_KEY, None), width="stretch")
        html('<div class="hr-footnote">The record is saved under your account and appears in the HR system\'s '
             'audit log. The HR API has no edit or delete for attendance records.</div>')
