"""HR System page (HR API mode): browse every connected read endpoint of the HR system.

Administration data (user accounts, roles, audit log, settings) is listed only for System Administrators; the
API enforces the same rule. Results are kept for two minutes per browser session to respect the API rate limit.
"""

from __future__ import annotations

import datetime as dt

import streamlit as st

from frontend.components import card, card_title, empty_state, html, page_header
from frontend.state import get_services
from repositories.api_repository import HRApiError, SessionExpiredError
from services.api_tools import flatten
from services.hr_api_service import PermissionDeniedError

CACHE_KEY = "hr_system_cache"
CACHE_SECONDS = 120
YEAR_PARAM = {"leave_balances", "holidays", "leave_usage"}
MONTH_PARAM = {"payroll", "attendance_monthly"}


def _load(key: str, params: dict, force: bool):
    cache = st.session_state.setdefault(CACHE_KEY, {})
    ck = (key, tuple(sorted(params.items())))
    hit = cache.get(ck)
    if hit and not force and (dt.datetime.now() - hit[0]).total_seconds() < CACHE_SECONDS:
        return hit[1], hit[0]
    rows = get_services().api.read(key, **params)
    now = dt.datetime.now()
    cache[ck] = (now, rows)
    return rows, now


def render_hr_system() -> None:
    svc = get_services()
    page_header("HR System", "Live data from the connected HR system (read-only browser)", "hub")
    if svc.api is None:
        empty_state("Connect the HR API (DATA_SOURCE=api) to browse the HR system.", "cloud_off")
        return
    endpoints = svc.api.available()
    groups = list(dict.fromkeys(e.group for e in endpoints))

    with card("hrs_pick"):
        c1, c2, c3, c4 = st.columns([1.1, 1.5, 0.8, 0.6], vertical_alignment="bottom")
        group = c1.selectbox("Area", groups, key="hrs_group")
        by_title = {e.title: e for e in endpoints if e.group == group}
        ep = by_title[c2.selectbox("Data", list(by_title), key=f"hrs_ep_{group}")]
        today = dt.date.today()
        params: dict = {}
        if ep.key in YEAR_PARAM or ep.key in MONTH_PARAM:
            params["year"] = c3.number_input("Year", 2000, today.year + 1, today.year, key=f"hrs_year_{ep.key}")
        if ep.key in MONTH_PARAM:
            month = c4.selectbox("Month", list(range(1, 13)), index=max(0, today.month - 2),
                                 format_func=lambda m: dt.date(2000, m, 1).strftime("%b"), key=f"hrs_m_{ep.key}")
            params["month"] = month
        force = st.button("Refresh", key="hrs_refresh", icon=":material/refresh:")

    try:
        rows, fetched = _load(ep.key, params, force)
    except SessionExpiredError:
        raise
    except PermissionDeniedError as exc:
        st.warning(str(exc), icon=":material/lock:")
        return
    except HRApiError as exc:
        st.error(f"The HR system could not provide {ep.title.lower()}: {exc}", icon=":material/cloud_off:")
        return

    df = flatten(rows)
    with card("hrs_table"):
        card_title(ep.title, f"{len(df)} row(s) · {ep.path}")
        html(f'<div class="hr-system-meta">Fetched {fetched:%d %b %Y, %I:%M %p}. Ask the AI HR Assistant about '
             'this data in plain language.</div>')
        if df.empty:
            empty_state("The HR system returned no rows for this selection.")
            return
        st.dataframe(df, hide_index=True, width="stretch", height=min(560, 38 + 35 * len(df)))
        st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{ep.key}_{today:%Y%m%d}.csv", mime="text/csv", icon=":material/download:",
                           key="hrs_csv")
