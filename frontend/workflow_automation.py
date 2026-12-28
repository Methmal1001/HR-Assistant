"""Workflow Automation page (n8n): overview, workflows, execution history, schedules, details, settings.

HR staff can see the automation status and run the workflows their role allows. There is no workflow
editing or n8n administration here - that stays in n8n, for its administrators.
"""

from __future__ import annotations

import datetime as dt

import pandas as pd
import streamlit as st

from frontend import charts
from frontend.components import (KPI, badge, banner, card, card_title, chip, empty_state, esc, html, kpi_cards,
                                 page_header, status_styler)
from frontend.state import get_services
from services import automation_catalog as catalog
from services.automation_service import AutomationError, AutomationSnapshot
from utils.formatters import fmt_date

SNAPSHOT_KEY = "wf_snapshot"
SNAPSHOT_SECONDS = 30
NOTICE_KEY = "wf_notice"


def _who(svc) -> tuple[str, list[str] | None]:
    """(label for the run log, roles). Demo mode has no login: roles=None (simulated data only)."""
    user = getattr(svc, "user", None)
    if user is None:
        return "Demo user", None
    return f"{user.display_name} ({user.username})", list(user.roles)


def _snapshot(force: bool = False) -> AutomationSnapshot:
    svc = get_services()
    cached = st.session_state.get(SNAPSHOT_KEY)
    if not force and cached and (dt.datetime.now() - cached[0]).total_seconds() < SNAPSHOT_SECONDS:
        return cached[1]
    with st.spinner("Checking n8n..."):
        snap = svc.automation.snapshot()
    st.session_state[SNAPSHOT_KEY] = (dt.datetime.now(), snap)
    return snap


def _refresh() -> None:
    st.session_state.pop(SNAPSHOT_KEY, None)


def _fmt_dt(value: dt.datetime | None) -> str:
    if value is None:
        return "-"
    local = value.astimezone(catalog.TZ)
    return local.strftime("%d %b %Y, %I:%M %p")


def _notice() -> None:
    notice = st.session_state.pop(NOTICE_KEY, None)
    if notice:
        kind, text = notice
        (st.success if kind == "ok" else st.error)(text, icon=":material/check_circle:" if kind == "ok"
                                                  else ":material/error:")


# --------------------------------------------------------------------------------------------- actions
def _run(key: str, params: dict) -> None:
    svc = get_services()
    label, roles = _who(svc)
    try:
        run = svc.automation.trigger(key, label, roles, params)
    except AutomationError as exc:
        st.session_state[NOTICE_KEY] = ("bad", f"{catalog.WORKFLOW_BY_KEY[key].title}: {exc}")
    else:
        st.session_state[NOTICE_KEY] = ("ok", f"{catalog.WORKFLOW_BY_KEY[key].title} was sent to n8n "
                                              f"(request {run.request_id}). The result appears in the execution "
                                              "history when the workflow finishes.")
    _refresh()


def _run_controls(view, snap: AutomationSnapshot, key_prefix: str) -> None:
    wf = view.definition
    svc = get_services()
    _, roles = _who(svc)
    if wf.system:
        return
    allowed = wf.can_run(roles)
    reason = None
    if not snap.status.enabled:
        reason = "Workflow automation is turned off (N8N_ENABLED=false)."
    elif not snap.status.reachable:
        reason = "n8n is not reachable."
    elif not snap.status.webhook_secret_set:
        reason = "N8N_WEBHOOK_SECRET is not configured."
    elif not allowed:
        reason = f"Allowed for: {', '.join(wf.manual_roles)}."
    params = {}
    if wf.manual_option:
        opts = dict(wf.manual_option.options)
        params[wf.manual_option.name] = st.selectbox(wf.manual_option.label, list(opts), format_func=opts.get,
                                                     key=f"{key_prefix}_opt_{wf.key}", disabled=reason is not None)
    label = "Check for new items now" if wf.event_driven else "Run now"
    st.button(label, key=f"{key_prefix}_run_{wf.key}", icon=":material/play_arrow:", type="primary",
              disabled=reason is not None, help=reason or "Starts the workflow in n8n with the current data.",
              on_click=_run, args=(wf.key, params), width="stretch")


# --------------------------------------------------------------------------------------------- sections
def _overview(snap: AutomationSnapshot, history: pd.DataFrame) -> None:
    svc = get_services()
    k = svc.automation.kpis(snap)
    unknown = "n/a" if k["active"] is None else None
    last = k["last"]
    kpi_cards([
        KPI("Total Workflows", str(k["total"]), "HR automation workflows", "account_tree", "blue"),
        KPI("Active Workflows", unknown or str(k["active"]), "Enabled in n8n" if not unknown else "Needs N8N_API_KEY",
            "toggle_on", "green"),
        KPI("Inactive Workflows", unknown or str(k["inactive"]), "Not imported or switched off" if not unknown
            else "Needs N8N_API_KEY", "toggle_off", "amber"),
        KPI("Successful Executions", str(k["success"]), "All recorded runs", "task_alt", "teal"),
        KPI("Failed Executions", str(k["failed"]), "All recorded runs", "error", "red"),
        KPI("Last Execution", _fmt_dt(last.started_at) if last else "-",
            esc(f"{catalog.WORKFLOW_BY_KEY[last.workflow].title} · {last.status}") if last else "No runs yet",
            "schedule", "violet"),
    ])
    hr_history = history[~history["workflow_key"].isin([w.key for w in catalog.WORKFLOWS if w.system])]
    c1, c2 = st.columns([1.5, 1], gap="medium")
    with c1, card("wf_trend"):
        card_title("Execution Trend", "Workflow executions per day (last 14 days), by status")
        if hr_history.empty:
            empty_state("No executions recorded yet.", "timeline")
        else:
            charts.show(charts.execution_trend(hr_history), "wf_trend")
    with c2, card("wf_by_workflow"):
        card_title("Executions by Workflow", "All recorded runs, by status")
        if hr_history.empty:
            empty_state("No executions recorded yet.", "bar_chart")
        else:
            charts.show(charts.executions_by_workflow(hr_history), "wf_by_wf")


def _workflow_cards(snap: AutomationSnapshot) -> None:
    views = [v for v in snap.workflows if not v.definition.system]
    cols = st.columns(2, gap="medium")
    for i, view in enumerate(views):
        wf, last = view.definition, view.last_run
        with cols[i % 2], card(f"wf_card_{wf.key}"):
            html(f'<div class="hr-wf-head"><div class="hr-wf-name">{esc(wf.title)}</div>'
                 f'{badge(view.status_label)}</div>'
                 f'<div class="hr-wf-meta">{chip(wf.category, "", "label")}{chip(wf.trigger_label, "", "bolt")}</div>'
                 f'<p class="hr-wf-desc">{esc(wf.description)}</p>'
                 '<dl class="hr-dl hr-wf-dl">'
                 f'<dt>Last execution</dt><dd>{esc(_fmt_dt(last.started_at) if last else "Never")}</dd>'
                 f'<dt>Last result</dt><dd>{badge(last.status.capitalize()) if last else "-"} '
                 f'{esc(last.summary if last else "")}</dd>'
                 f'<dt>Next scheduled</dt><dd>{esc(_fmt_dt(view.next_run) if view.next_run else "Event / manual only")}</dd>'
                 '</dl>')
            _run_controls(view, snap, "card")


def _history(snap: AutomationSnapshot, history: pd.DataFrame) -> None:
    with card("wf_history"):
        card_title("Execution History", "Every run recorded by the app and n8n - results contain counts only, "
                                        "no employee records")
        c1, c2, c3 = st.columns([1.4, 1, 1.2])
        titles = {w.key: w.title for w in catalog.WORKFLOWS}
        wfs = c1.multiselect("Workflow", list(titles), format_func=titles.get, key="wf_hist_wf", placeholder="All")
        statuses = c2.multiselect("Status", charts.RUN_STATUS_ORDER, key="wf_hist_status", placeholder="All")
        today = catalog.now().date()
        rng = c3.date_input("Date range", value=(today - dt.timedelta(days=30), today), key="wf_hist_range",
                            format="DD/MM/YYYY")
        start, end = (rng if isinstance(rng, (tuple, list)) and len(rng) == 2 else (None, None))
        view = get_services().automation.filter_history(history, wfs, statuses, start, end)
        if view.empty:
            empty_state("No executions match the filters.", "history")
            return
        shown = view.drop(columns=["workflow_key"])
        st.dataframe(status_styler(shown), hide_index=True, width="stretch", height=min(520, 38 + 35 * len(shown)),
                     column_config={"Started": st.column_config.DatetimeColumn(format="DD MMM YYYY, hh:mm a"),
                                    "Duration (s)": st.column_config.NumberColumn(format="%.1f"),
                                    "Result": st.column_config.TextColumn(width="large"),
                                    "Request ID": st.column_config.TextColumn(width="small")})
        st.download_button("Download CSV", shown.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"workflow_history_{today:%Y%m%d}.csv", mime="text/csv",
                           icon=":material/download:", key="wf_hist_csv")
    _report_downloads()


def _report_downloads() -> None:
    reports = get_services().automation.report_files()
    with card("wf_reports"):
        card_title("Generated Reports", "Excel files saved by the Attendance Report workflow - download them here")
        if not reports:
            empty_state("No reports yet. Run Attendance Report Generation from the Workflows tab.", "reports")
            return
        xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        for i, rep in enumerate(reports):
            c1, c2, c3 = st.columns([3, 1.4, 1])
            c1.markdown(f"**{esc(rep['name'])}**")
            c2.caption(f"{_fmt_dt(rep['modified'])} · {rep['size'] / 1024:.0f} KB")
            c3.download_button("Download", rep["path"].read_bytes(), file_name=rep["name"], mime=xlsx,
                               icon=":material/download:", key=f"wf_report_{i}", width="stretch")


def _schedules(snap: AutomationSnapshot) -> None:
    rows = []
    for view in snap.workflows:
        wf = view.definition
        for s in wf.schedules:
            nxt = catalog.next_run(s.cron, snap.taken_at)
            rows.append({"Workflow": wf.title, "Schedule": s.description, "Cron (Asia/Colombo)": s.cron,
                         "Next run": nxt.replace(tzinfo=None) if nxt else None,
                         "Last execution": view.last_run.started_at.astimezone(catalog.TZ).replace(tzinfo=None)
                         if view.last_run else None,
                         "Last result": view.last_run.status.capitalize() if view.last_run else "-",
                         "Status": view.status_label})
    with card("wf_schedules"):
        card_title("Scheduled Workflows", "Schedules run inside n8n (Asia/Colombo time), also when nobody has the "
                                          "app open")
        df = pd.DataFrame(rows).sort_values("Next run")
        st.dataframe(status_styler(df, ("Status", "Last result")), hide_index=True, width="stretch",
                     column_config={"Next run": st.column_config.DatetimeColumn(format="ddd DD MMM, hh:mm a"),
                                    "Last execution": st.column_config.DatetimeColumn(format="DD MMM YYYY, hh:mm a")})
        if not snap.status.enabled or not snap.status.reachable:
            html('<div class="hr-footnote">n8n is not connected, so these schedules are not running at the moment. '
                 'Missed runs are not repeated when n8n starts again.</div>')


def _onboarding_tasks() -> None:
    svc = get_services()
    tasks = svc.automation.onboarding_tasks()
    card_title("Onboarding Tasks", "Created by the onboarding workflow; tick a task when it is done")
    if not tasks:
        empty_state("No onboarding tasks yet. They are created when a new joiner is detected.", "checklist")
        return
    names = {e.employee_id: e.full_name for e in svc.employees.all()}
    df = pd.DataFrame([{"id": t.id, "Done": t.done, "Employee": f"{names.get(t.employee_id, '?')} ({t.employee_id})",
                        "Task": t.title, "Owner": t.owner, "Due": t.due_date,
                        "Completed by": t.done_by or ""} for t in tasks])
    label, roles = _who(svc)
    can_edit = catalog.WORKFLOW_BY_KEY["onboarding"].can_run(roles)
    locked = True if not can_edit else ["id", "Employee", "Task", "Owner", "Due", "Completed by"]
    edited = st.data_editor(df, hide_index=True, width="stretch", key="wf_tasks", disabled=locked,
                            column_config={"id": None, "Due": st.column_config.DateColumn(format="DD MMM YYYY")})
    changed = edited[edited["Done"] != df["Done"]]
    if can_edit and len(changed):
        for row in changed.itertuples():
            svc.automation.set_task_done(int(row.id), bool(row.Done), label, roles)
        st.toast(f"{len(changed)} onboarding task(s) updated.", icon=":material/check_circle:")
        st.rerun()


def _details(snap: AutomationSnapshot, history: pd.DataFrame) -> None:
    titles = {w.key: w.title for w in catalog.WORKFLOWS}
    key = st.selectbox("Workflow", list(titles), format_func=titles.get, key="wf_detail")
    view = snap.view(key)
    wf = view.definition
    c1, c2 = st.columns([1.3, 1], gap="medium")
    with c1, card("wf_detail_info"):
        card_title(wf.title, wf.category, badge(view.status_label))
        html(f'<p class="hr-wf-desc">{esc(wf.description)}</p>'
             f'<p class="hr-wf-desc"><b>Purpose:</b> {esc(wf.purpose)}</p>'
             '<div class="hr-wf-steps">' + "".join(f'<div class="hr-wf-step"><span>{i}</span>{esc(s)}</div>'
                                                    for i, s in enumerate(wf.steps, 1)) + '</div>')
        if not wf.system:
            _run_controls(view, snap, "detail")
    with c2, card("wf_detail_cfg"):
        card_title("Configuration", "Read-only - workflows are edited in n8n by its administrators")
        schedules = "<br>".join(esc(s.description) for s in wf.schedules) or "None (event / manual)"
        html('<dl class="hr-dl">'
             f'<dt>Trigger type</dt><dd>{esc(wf.trigger_label)}</dd>'
             f'<dt>Schedules</dt><dd>{schedules}</dd>'
             f'<dt>Time zone</dt><dd>{esc(catalog.TIMEZONE_NAME)}</dd>'
             f'<dt>n8n workflow</dt><dd>{esc(wf.n8n_name)}</dd>'
             f'<dt>Webhook path</dt><dd>/webhook/{esc(wf.webhook_path)}</dd>'
             f'<dt>Manual run</dt><dd>{esc(", ".join(wf.manual_roles)) if not wf.system else "Settings > Test webhook"}</dd>'
             f'<dt>Sends e-mail</dt><dd>{"Yes" if wf.notifies else "No"}</dd>'
             f'<dt>Data</dt><dd>{esc(get_services().automation.data_mode.capitalize())} mode</dd>'
             '</dl>')
    if wf.key == "onboarding":
        with card("wf_tasks_card"):
            _onboarding_tasks()
    with card("wf_detail_hist"):
        card_title("Recent Executions", f"Last 20 runs of {wf.title}")
        runs = history[history["workflow_key"] == key].head(20).drop(columns=["workflow_key", "Workflow"])
        if runs.empty:
            empty_state("This workflow has not run yet.", "history")
        else:
            st.dataframe(status_styler(runs), hide_index=True, width="stretch",
                         column_config={"Started": st.column_config.DatetimeColumn(format="DD MMM YYYY, hh:mm a")})


def _test_connection() -> None:
    _refresh()


def _test_webhook() -> None:
    svc = get_services()
    label, _ = _who(svc)
    try:
        answer, seconds = svc.automation.test_webhook(label)
    except AutomationError as exc:
        st.session_state[NOTICE_KEY] = ("bad", f"Webhook test failed: {exc}")
        return
    if answer.ok and answer.n8n_to_app:
        st.session_state[NOTICE_KEY] = ("ok", f"Webhook test passed in {seconds:.1f} s: the app reached n8n and n8n "
                                              "reached the automation API.")
    elif answer.ok:
        st.session_state[NOTICE_KEY] = ("bad", f"n8n answered in {seconds:.1f} s, but it could not reach the "
                                               "automation API. Is it running (run_automation_api.bat), and does "
                                               "HR_ASSISTANT_API_URL in n8n point to it?")
    else:
        st.session_state[NOTICE_KEY] = ("bad", "n8n answered the webhook test with an error.")


def _settings(snap: AutomationSnapshot) -> None:
    s = snap.status
    svc = get_services()
    _, roles = _who(svc)
    c1, c2 = st.columns([1.2, 1], gap="medium")
    with c1, card("wf_settings_conn"):
        card_title("n8n Connection", "Configured in .env by an administrator (N8N_* settings)", badge(s.label))
        api_key = {True: "Accepted", False: "Refused", None: "Not configured" if not
                   svc.settings.n8n_api_key else "Not checked"}[s.api_key_ok]
        html('<dl class="hr-dl">'
             f'<dt>Integration</dt><dd>{"Enabled" if s.enabled else "Disabled (N8N_ENABLED=false)"}</dd>'
             f'<dt>n8n base URL</dt><dd>{esc(s.base_url)}</dd>'
             f'<dt>Environment</dt><dd>{esc(s.environment.capitalize())}</dd>'
             f'<dt>Data mode</dt><dd>{esc(svc.automation.data_mode.capitalize())}</dd>'
             f'<dt>Connection</dt><dd>{esc("Reachable" if s.reachable else "Not reachable" if s.enabled else "-")}</dd>'
             f'<dt>API key</dt><dd>{esc(api_key)}</dd>'
             f'<dt>Webhook secret</dt><dd>{"Configured" if s.webhook_secret_set else "Not configured"}</dd>'
             f'<dt>Last successful connection</dt><dd>{esc(_fmt_dt(s.last_success))}</dd>'
             f'<dt>Checked</dt><dd>{esc(_fmt_dt(s.checked_at))}</dd>'
             '</dl>')
        b1, b2 = st.columns(2)
        b1.button("Test connection", key="wf_test_conn", icon=":material/network_check:", on_click=_test_connection,
                  disabled=not s.enabled, width="stretch")
        b2.button("Test webhook", key="wf_test_hook", icon=":material/webhook:", on_click=_test_webhook,
                  disabled=not (s.enabled and s.reachable and s.webhook_secret_set), width="stretch",
                  help="Round trip: app -> n8n -> automation API -> app. Sends no HR data.")
        if roles and "System Administrator" in roles and s.enabled:
            st.link_button("Open the n8n editor", s.base_url, icon=":material/open_in_new:")
    with c2, card("wf_settings_msgs"):
        card_title("Integration Messages")
        if s.message:
            banner(esc(s.message), "info" if s.reachable or not s.enabled else "warn",
                   "info" if s.reachable or not s.enabled else "cloud_off")
        for e in s.errors:
            banner(esc(e), "bad", "error")
        for w in s.warnings:
            banner(esc(w), "warn", "warning")
        html('<div class="hr-footnote">Secrets (API key, webhook secret, automation API token, service account '
             'password) are kept in the .env file on this computer and in n8n credentials. They are never shown or '
             'sent to the browser.</div>')


# --------------------------------------------------------------------------------------------- page
def render_workflow_automation() -> None:
    svc = get_services()
    page_header("Workflow Automation", "Automated HR workflows with n8n - monitoring, reports and notifications",
                "account_tree")
    if svc.automation is None:
        empty_state("Workflow automation is not available.", "account_tree")
        return
    _notice()
    snap = _snapshot()
    s = snap.status
    top = st.columns([4, 1], vertical_alignment="center")
    with top[0]:
        kind = "ok" if s.reachable else "" if not s.enabled else "bad"
        html(f'<div class="hr-wf-status">{chip(f"n8n: {s.label}", kind, "hub")}'
             f'{chip(f"{svc.automation.data_mode.capitalize()} data", "", "database")}'
             f'{chip("Asia/Colombo", "", "public")}<span class="hr-footnote">Updated {snap.taken_at:%I:%M:%S %p}'
             '</span></div>')
    top[1].button("Refresh", key="wf_refresh", icon=":material/refresh:", on_click=_refresh, width="stretch")
    if svc.automation.data_mode == "demo":
        banner("Demo mode: workflows use the fictional demonstration data and every result is marked "
               "<b>simulated</b>. No HR system records are read or changed.", "warn", "science")
    if not s.enabled:
        banner("Workflow automation is turned off. Set <b>N8N_ENABLED=true</b> and the other N8N_* values in .env "
               "(see automation/README.md). Everything else in the app works as usual.", "info", "info")

    history = svc.automation.history_frame(snap.runs)
    tabs = st.tabs([":material/dashboard: Overview", ":material/account_tree: Workflows",
                    ":material/history: Execution History", ":material/event_repeat: Schedules",
                    ":material/info: Workflow Details", ":material/settings_ethernet: Integration Settings"])
    with tabs[0]:
        _overview(snap, history)
    with tabs[1]:
        _workflow_cards(snap)
    with tabs[2]:
        _history(snap, history)
    with tabs[3]:
        _schedules(snap)
    with tabs[4]:
        _details(snap, history)
    with tabs[5]:
        _settings(snap)
