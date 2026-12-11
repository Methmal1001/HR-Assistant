"""Session-level state: the service container and cached Ollama status."""

from __future__ import annotations

import datetime as dt
import threading

import streamlit as st

from config.settings import get_settings
from services.container import ServiceContainer, build_container
from services.ollama_service import OllamaService, OllamaStatus


REFRESH_EVERY = dt.timedelta(minutes=1)


def get_services() -> ServiceContainer:
    """One container per browser session, so demo actions (e.g. leave approval) stay session-local.

    Today's attendance follows the clock, so the figures are refreshed at most once a minute while
    the app is open, and everything is rebuilt (including the daily demo data refresh) on a new day.
    """
    svc = st.session_state.get("services")
    now = dt.datetime.now()
    if svc is not None and svc.attendance.snapshot.date() != now.date():
        reload_services()
        svc = None
    if svc is None:
        svc = st.session_state["services"] = build_container(get_settings())
    elif now - svc.attendance.snapshot >= REFRESH_EVERY:
        svc.attendance.refresh()
    return svc


def reload_services() -> None:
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
