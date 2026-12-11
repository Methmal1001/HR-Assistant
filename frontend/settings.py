"""Settings page: Ollama connection, data source, appearance, application info."""

from __future__ import annotations

import platform
import time

import streamlit as st

from config.constants import APP_PHASE, APP_VERSION
from config.settings import BASE_DIR
from services.container import chat_dir
from frontend.components import card, card_title, chip, html
from frontend.state import current_ollama_status, get_services, reload_services
from frontend.theme import current_theme
from repositories.chat_repository import ChatHistoryError
from services.ollama_service import OllamaError
from utils.formatters import esc, fmt_date, fmt_datetime


def _dl(rows: list[tuple[str, str]]) -> None:
    html('<dl class="hr-dl">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>")


def _delete_all_chats() -> None:
    svc = get_services()
    try:
        count = svc.chats.delete_all()
    except ChatHistoryError as exc:
        st.toast(str(exc), icon=":material/error:")
        return
    st.session_state.pop("chat_active_conversation", None)
    st.toast(f"Deleted {count} conversation(s).", icon=":material/delete:")


def _rel_folder(svc) -> str:
    path = chat_dir(svc.settings, svc.user)
    try:
        return path.relative_to(BASE_DIR).as_posix() + "/"
    except ValueError:
        return path.name + "/"


def _chat_history_card(svc) -> None:
    try:
        conversations = svc.chats.list()
    except Exception:  # noqa: BLE001
        conversations = []
    card_title("AI Chat History", "Conversations are saved on this computer only")
    _dl([
        ("Saved conversations", str(len(conversations))),
        ("Last activity", esc(fmt_datetime(conversations[0].updated_at)) if conversations else "-"),
        ("Folder", esc(_rel_folder(svc))),
    ])
    st.write("")
    with st.popover("Delete all conversations", icon=":material/delete_sweep:", width="stretch",
                    disabled=not conversations):
        st.markdown(f"**Delete all {len(conversations)} conversation(s)?**  \nThis cannot be undone.")
        st.button("Delete all", icon=":material/delete_forever:", key="chat_delete_all", type="primary",
                  on_click=_delete_all_chats, width="stretch")


def render_settings() -> None:
    svc = get_services()
    s = svc.settings
    html(
        '<div class="hr-header"><div class="hr-header-left"><div class="hr-header-icon">'
        '<span class="msr">settings</span></div><div><h1>Settings</h1>'
        '<p>AI connection, data source, appearance and application information</p></div></div></div>'
    )

    c1, c2 = st.columns(2, gap="medium")
    with c1, card("set_ollama"):
        status = current_ollama_status()
        state = (chip("Connected", "ok", "check_circle") if status.ready
                 else chip("Model missing", "warn", "warning") if status.running
                 else chip("Not connected", "bad", "cloud_off"))
        card_title("Local AI (Ollama)", "The assistant uses only your locally installed model", right=state)
        _dl([
            ("Ollama API URL", esc(s.ollama_base_url)),
            ("Model", esc(s.ollama_model)),
            ("Model available", "Yes" if status.model_available else "No"),
            ("Ollama version", esc(status.version or "-")),
            ("Response latency", f"{status.latency_ms} ms" if status.latency_ms is not None else "-"),
            ("Installed models", esc(", ".join(status.available_models) or "-")),
            ("Status", esc(status.message)),
        ])
        st.write("")
        b1, b2 = st.columns(2)
        if b1.button("Test connection", icon=":material/network_check:", type="primary", width="stretch"):
            with st.spinner("Checking Ollama..."):
                status = current_ollama_status(force=True)
            if status.ready:
                st.success(status.message, icon=":material/check_circle:")
            elif status.running:
                st.warning(status.message, icon=":material/warning:")
            else:
                st.error(status.message, icon=":material/cloud_off:")
        if b2.button("Test model response", icon=":material/smart_toy:", width="stretch"):
            started = time.perf_counter()
            try:
                with st.spinner(f"Asking {s.ollama_model} for a short reply (first call may take a while)..."):
                    reply = svc.ollama.chat([{"role": "user", "content": "Reply with exactly: HR assistant ready."}])
                st.success(f"Model replied in {time.perf_counter() - started:.1f}s: \"{reply.strip()[:120]}\"",
                           icon=":material/check_circle:")
            except OllamaError as exc:
                st.error(str(exc), icon=":material/error:")
        st.caption("To change the URL or model, edit the .env file (see .env.example) and restart the app.")

    with c2, card("set_data"):
        api = s.data_source == "api"
        card_title("HR Data Source", "Test mode: live data from the HR API (read-only)" if api
                   else "Phase 1 uses local, fictional demonstration data")
        dmin, dmax = svc.attendance.date_range()
        head = svc.employees.headcount()
        location = ([("API address", esc(s.hr_api_base_url or "-")),
                     ("Signed in as", esc(f"{svc.user.display_name} ({svc.user.username}) - {svc.user.role_label}")
                                         if svc.user else "-"),
                     ("Refreshed", f"every {s.hr_api_cache_seconds // 60} min, or with Reload data")]
                    if api else [("Data folder", esc(s.data_dir.name + "/"))])
        _dl([
            ("Source", esc(svc.repositories.source_name)),
            *location,
            ("Employees", f"{head['total_records']} ({head['current']} current)"),
            ("Attendance records", f"{len(svc.attendance.records()):,}"),
            ("Attendance period", f"{esc(fmt_date(dmin))} - {esc(fmt_date(dmax))}"),
            ("Leave requests", str(len(svc.leave.dataframe()))),
            ("Reference date", esc(fmt_date(svc.attendance.reference_date(), long=True))),
        ])
        st.write("")
        if st.button("Reload data", icon=":material/refresh:", width="stretch",
                     help=("Downloads the data from the HR API again" if api else "Re-reads the JSON files")
                     + " and discards demo leave approvals made in this session."):
            reload_services()
            st.toast("Data reloaded from the HR API." if api else "Data reloaded from disk.",
                     icon=":material/check_circle:")
            st.rerun()
        st.caption("Change the source with DATA_SOURCE in the .env file (api or json), then restart the app."
                   if api else "Regenerate the demo data with: python scripts/generate_sample_data.py")

    c3, c4 = st.columns(2, gap="medium")
    with c3, card("set_theme"):
        theme = current_theme()
        card_title("Appearance", "Light and dark themes are supported")
        _dl([("Current theme", "Dark" if theme == "dark" else "Light")])
        st.write("")
        st.markdown(
            "To switch theme, open the **⋮ menu** (top-right) and pick **System**, **Light** or **Dark**. "
            "Cards, the sidebar and charts switch immediately."
        )
    with c3, card("set_chats"):
        _chat_history_card(svc)
    with c4, card("set_about"):
        card_title("About", s.app_name)
        _dl([
            ("Version", APP_VERSION),
            ("Phase", "Test mode - HR data from the HR API (read-only)" if s.data_source == "api" else esc(APP_PHASE)),
            ("Company", esc(s.company_name)),
            ("Python", esc(platform.python_version())),
            ("Streamlit", esc(st.__version__)),
            ("AI runtime", "Ollama (local) - no cloud or paid AI services"),
            ("Privacy", "HR data is read from your own HR API; AI processing stays on this computer" if s.data_source == "api" else "All data and AI processing stay on this computer"),
        ])
