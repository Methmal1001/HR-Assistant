"""HR AI Assistant - Streamlit entry point.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import functools
import logging

import streamlit as st

from config.constants import NAV_ICONS
from config.settings import BASE_DIR, get_settings

ICON_PATH = str(BASE_DIR / "assets" / "images" / "icon.svg")
LOGO_PATH = str(BASE_DIR / "assets" / "images" / "logo.svg")
PAGE_PATHS = ("dashboard", "assistant", "employees", "attendance", "leave", "reports", "workflows", "hr-system",
              "settings")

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
from frontend.hr_system import render_hr_system  # noqa: E402
from frontend.workflow_automation import render_workflow_automation  # noqa: E402
from frontend.leave_management import render_leave  # noqa: E402
from frontend.reports import render_reports  # noqa: E402
from frontend.settings import render_settings  # noqa: E402
from frontend.login import render_login  # noqa: E402
from frontend.state import (current_ollama_status, current_user, end_session, get_services,  # noqa: E402
                            login_required, reload_services, warm_up_model)
from repositories.api_repository import SessionExpiredError  # noqa: E402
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
            f'<div>{"HR API test data" if svc.settings.data_source == "api" else "Fictional demonstration data"}</div>'
            '</div>'
        )


def _sign_out() -> None:
    end_session("You have signed out.")


def _user_card() -> None:
    """Signed-in user with a Sign out button (HR API source only)."""
    user = current_user()
    if user is None:
        return
    with st.sidebar, st.container(key="hr_user_card"):
        html(
            '<div class="hr-user">'
            f'<div class="hr-user-avatar">{esc(user.initials)}</div>'
            f'<div class="hr-user-text"><b>{esc(user.display_name)}</b>'
            f'<span>{esc(user.role_label)} · {esc(user.username)}</span></div>'
            '</div>'
        )
        st.button("Sign out", key="hr_sign_out", icon=":material/logout:", on_click=_sign_out, width="stretch")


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

    if login_required() and current_user() is None:
        # Every page address shows the login form, so a bookmarked link (e.g. /settings) opens that page
        # after signing in instead of a "page not found" message.
        st.navigation([st.Page(functools.partial(render_login), title="Sign in", icon=":material/login:",
                               url_path=path, default=path == "dashboard") for path in PAGE_PATHS],
                      position="hidden").run()
        return

    try:
        svc = get_services()
    except SessionExpiredError as exc:
        end_session(str(exc))
        st.rerun()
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
        "workflows": st.Page(guarded(render_workflow_automation), title="Workflow Automation",
                             icon=NAV_ICONS["Workflow Automation"], url_path="workflows"),
        "settings": st.Page(guarded(render_settings), title="Settings", icon=NAV_ICONS["Settings"],
                            url_path="settings"),
    }
    if svc.api is not None:
        pages["hr-system"] = st.Page(guarded(render_hr_system), title="HR System", icon=":material/hub:",
                                     url_path="hr-system")
    nav.PAGES.clear()
    nav.PAGES.update(pages)

    current = st.navigation({
        "Overview": [pages["dashboard"], pages["assistant"]],
        "Workforce": [pages["employees"], pages["attendance"], pages["leave"]],
        "Insights": [pages["reports"], pages["workflows"]],
        "System": [pages[k] for k in ("hr-system", "settings") if k in pages],
    })
    if current.url_path == "assistant":
        render_chat_sidebar()
    _sidebar_footer()
    _user_card()
    watch_theme()  # hidden; placed last in the sidebar so it adds no visible gap
    current.run()


main()
