"""Login page: sign in with an existing HR system account (DATA_SOURCE=api)."""

from __future__ import annotations

import logging

import streamlit as st

from config.settings import get_settings
from frontend.components import esc, html, icon
from frontend.state import NOTICE_KEY, set_user
from repositories.api_repository import AccountLockedError, HRApiError, InvalidCredentialsError
from services.auth_service import HR_STAFF_ROLES, AccessDeniedError, sign_in

logger = logging.getLogger(__name__)


def render_login() -> None:
    settings = get_settings()
    # The sidebar (navigation) is not available before signing in.
    html("<style>[data-testid='stSidebar'],[data-testid='stSidebarCollapsedControl'],"
         "[data-testid='stExpandSidebarButton']{display:none !important;}</style>")

    _, mid, _ = st.columns([1, 1.15, 1])
    with mid, st.container(key="login_card"):
        html(
            '<div class="hr-login-head">'
            f'<div class="hr-login-icon">{icon("smart_toy")}</div>'
            f'<h1>{esc(settings.app_name)}</h1>'
            f'<p>Sign in with your HR system account</p>'
            '</div>'
        )
        notice = st.session_state.pop(NOTICE_KEY, None)
        if notice:
            st.info(notice, icon=":material/info:")
        with st.form("login_form", border=False, enter_to_submit=True):
            username = st.text_input("Username", key="login_username", placeholder="e.g. emp0002",
                                     autocomplete="username", max_chars=100)
            password = st.text_input("Password", key="login_password", type="password",
                                     autocomplete="current-password", max_chars=200)
            submitted = st.form_submit_button("Sign in", type="primary", icon=":material/login:", width="stretch")
        if submitted:
            _attempt(settings, username, password)
        html(
            '<div class="hr-login-foot">'
            f'{icon("verified_user")} Your password is checked by the HR system and never stored by this app. '
            f'Access: {esc(", ".join(HR_STAFF_ROLES))}.'
            '</div>'
        )


def _attempt(settings, username: str, password: str) -> None:
    try:
        with st.spinner("Signing in..."):
            user = sign_in(settings, username, password)
    except (InvalidCredentialsError, AccountLockedError, AccessDeniedError) as exc:
        st.error(str(exc), icon=":material/lock:")
        return
    except HRApiError as exc:
        st.error(str(exc), icon=":material/cloud_off:")
        return
    except Exception:  # noqa: BLE001
        logger.exception("Unexpected sign-in error")
        st.error("Sign-in failed because of an unexpected error. It has been logged.", icon=":material/error:")
        return
    set_user(user)
    st.rerun()
