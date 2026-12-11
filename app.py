"""HR AI Assistant - Streamlit entry point.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import logging

import streamlit as st

from config.constants import NAV_ICONS
from config.settings import BASE_DIR, get_settings

ICON_PATH = str(BASE_DIR / "assets" / "images" / "icon.svg")
LOGO_PATH = str(BASE_DIR / "assets" / "images" / "logo.svg")

st.set_page_config(
    page_title="HR AI Assistant",
    page_icon=ICON_PATH,
    layout="wide",
    initial_sidebar_state="expanded",
)

from frontend import nav  # noqa: E402  (imports after set_page_config)
from frontend.ai_assistant import render_ai_assistant, render_chat_sidebar  # noqa: E402
from frontend.attendance import render_attendance  # noqa: E402
from frontend.components import esc, guarded, html  # noqa: E402
from frontend.dashboard import render_dashboard  # noqa: E402
from frontend.employees import render_employees  # noqa: E402
from frontend.leave_management import render_leave  # noqa: E402
from frontend.reports import render_reports  # noqa: E402
from frontend.settings import render_settings  # noqa: E402
from frontend.state import current_ollama_status, get_services, reload_services, warm_up_model  # noqa: E402
from frontend.theme import inject_css, watch_theme  # noqa: E402
from repositories.base import DataLoadError  # noqa: E402
from utils.formatters import fmt_date_or_datetime  # noqa: E402
from utils.helpers import setup_logging  # noqa: E402

logger = logging.getLogger("hr_assistant")


def _startup_error(title: str, message: str) -> None:
    st.title("HR AI Assistant")
    st.error(f"**{title}**\n\n{message}", icon=":material/error:")
    if st.button("Try again", icon=":material/refresh:"):
        reload_services()
        st.rerun()
    st.stop()


def _sidebar_footer() -> None:
    svc = get_services()
    status = current_ollama_status()
    if status.ready:
        dot, text = "var(--hr-good-text)", f"AI online · {esc(svc.settings.ollama_model)}"
    elif status.running:
        dot, text = "var(--hr-warn-text)", "AI model not installed"
    else:
        dot, text = "var(--hr-bad-text)", "AI offline (Ollama not running)"
    with st.sidebar:
        html(
            '<div class="hr-side-footer">'
            f'<div><span class="hr-dot" style="background:{dot}"></span>&nbsp; <b>{text}</b></div>'
            f'<div style="margin-top:.35rem">Data as of <b>{esc(fmt_date_or_datetime(svc.attendance.as_of()))}</b></div>'
            '<div>Fictional demonstration data</div>'
            '</div>'
        )


def main() -> None:
    try:
        settings = get_settings()
    except RuntimeError as exc:
        _startup_error("Configuration error", str(exc))
        return
    setup_logging(settings.log_level)
    inject_css()

    try:
        st.logo(LOGO_PATH, icon_image=ICON_PATH, size="large")
    except Exception:  # noqa: BLE001 - logo is cosmetic
        logger.debug("Logo could not be displayed", exc_info=True)

    warm_up_model(settings.ollama_base_url, settings.ollama_model, settings.ollama_num_ctx)

    try:
        get_services()
    except DataLoadError as exc:
        _startup_error("The HR data could not be loaded", str(exc))
        return
    except Exception:  # noqa: BLE001
        logger.exception("Unexpected startup error")
        _startup_error("Unexpected startup error", "The application could not start. Check the terminal log for details.")
        return

    pages = {
        "dashboard": st.Page(guarded(render_dashboard), title="Dashboard", icon=NAV_ICONS["Dashboard"],
                             url_path="dashboard", default=True),
        "assistant": st.Page(guarded(render_ai_assistant), title="AI HR Assistant",
                             icon=NAV_ICONS["AI HR Assistant"], url_path="assistant"),
        "employees": st.Page(guarded(render_employees), title="Employee Management",
                             icon=NAV_ICONS["Employee Management"], url_path="employees"),
        "attendance": st.Page(guarded(render_attendance), title="Attendance Management",
                              icon=NAV_ICONS["Attendance Management"], url_path="attendance"),
        "leave": st.Page(guarded(render_leave), title="Leave Management", icon=NAV_ICONS["Leave Management"],
                         url_path="leave"),
        "reports": st.Page(guarded(render_reports), title="Reports & Analytics",
                           icon=NAV_ICONS["Reports & Analytics"], url_path="reports"),
        "settings": st.Page(guarded(render_settings), title="Settings", icon=NAV_ICONS["Settings"],
                            url_path="settings"),
    }
    nav.PAGES.clear()
    nav.PAGES.update(pages)

    current = st.navigation({
        "Overview": [pages["dashboard"], pages["assistant"]],
        "Workforce": [pages["employees"], pages["attendance"], pages["leave"]],
        "Insights": [pages["reports"]],
        "System": [pages["settings"]],
    })
    if current.url_path == "assistant":
        render_chat_sidebar()
    _sidebar_footer()
    watch_theme()  # hidden; placed last in the sidebar so it adds no visible gap
    current.run()


main()
