"""Session-level state: the service container and cached Ollama status."""

from __future__ import annotations

import datetime as dt
import threading

import streamlit as st

from config.settings import get_settings
from services.container import ServiceContainer, build_container
from services.ollama_service import OllamaService, OllamaStatus


REFRESH_EVERY = dt.timedelta(minutes=1)
USER_KEY = "auth_user"  # services.auth_service.UserSession of the signed-in user (DATA_SOURCE=api)
NOTICE_KEY = "auth_notice"  # message for the login page (e.g. "session expired")


def login_required() -> bool:
    """The HR API source needs a signed-in user; the local demo data does not."""
    return get_settings().data_source == "api"


def current_user():
    return st.session_state.get(USER_KEY)


def set_user(user) -> None:
    _clear_session()
    st.session_state[USER_KEY] = user


def end_session(notice: str | None = None) -> None:
    """Sign the user out (API session ended, data forgotten) and return to the login page."""
    from services.auth_service import sign_out

    user = st.session_state.get(USER_KEY)
    if user is not None:
        try:
            sign_out(user)
        except Exception:  # noqa: BLE001 - the local session is cleared regardless
            pass
    _clear_session()
    if notice:
        st.session_state[NOTICE_KEY] = notice


def _clear_session() -> None:
    """Everything that belongs to the previous user: data, open chat, report preview, widget values."""
    notice = st.session_state.get(NOTICE_KEY)
    for key in list(st.session_state.keys()):
        if key not in ("_hr_theme",):
            del st.session_state[key]
    if notice:
        st.session_state[NOTICE_KEY] = notice


def get_services() -> ServiceContainer:
    """One container per browser session, so demo actions (e.g. leave approval) stay session-local.

    Today's attendance follows the clock, so the figures are refreshed at most once a minute while
    the app is open, and everything is rebuilt (including the daily demo data refresh) on a new day.
    With the HR API source the data is read with the signed-in user's own session and refreshed every
    HR_API_CACHE_SECONDS; an expired session raises SessionExpiredError (the app returns to the login page).
    """
    settings = get_settings()
    user = current_user()
    if settings.data_source == "api" and user is None:
        from repositories.api_repository import SessionExpiredError

        raise SessionExpiredError("Please sign in.")
    svc = st.session_state.get("services")
    now = dt.datetime.now()
    if svc is not None and svc.attendance.snapshot.date() != now.date():
        reload_services()
        svc = None
    built = st.session_state.get("services_built_at")
    if (svc is not None and settings.data_source == "api" and built is not None
            and (now - built).total_seconds() >= max(settings.hr_api_cache_seconds, 60)):
        svc = None  # HR API source: pick up new data (and re-check the session)
    if svc is None:
        svc = st.session_state["services"] = build_container(settings, user=user)
        st.session_state["services_built_at"] = now
    elif now - svc.attendance.snapshot >= REFRESH_EVERY:
        svc.attendance.refresh()
    return svc


def reload_services() -> None:
    from repositories.api_repository import clear_cache

    user = current_user()
    if user is not None:
        clear_cache(user.username)  # HR API source: download this user's data again on the next build
    st.session_state.pop("services", None)
    st.session_state.pop("report_preview", None)
    ollama_status.clear()

@st.cache_resource(show_spinner=False)
def warm_up_model(base_url: str, model: str, num_ctx: int) -> bool:
    """Load the model into Ollama's memory in the background, once per server process."""

    def _run() -> None:
        service = OllamaService(base_url=base_url, model=model, num_ctx=num_ctx, timeout=600)
        if service.check_status().ready:
            service.warm_up()

    threading.Thread(target=_run, name="ollama-warmup", daemon=True).start()
    return True


@st.cache_data(ttl=20, show_spinner=False)
def ollama_status(base_url: str, model: str) -> OllamaStatus:
    return OllamaService(base_url=base_url, model=model).check_status()


def current_ollama_status(force: bool = False) -> OllamaStatus:
    settings = get_settings()
    if force:
        ollama_status.clear()
    return ollama_status(settings.ollama_base_url, settings.ollama_model)
