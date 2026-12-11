"""Page registry, filled by app.py, so pages can link to each other without circular imports."""

from __future__ import annotations

import streamlit as st

PAGES: dict[str, object] = {}


def link(page_key: str, label: str, icon: str = ":material/arrow_forward:") -> None:
    page = PAGES.get(page_key)
    if page is not None:
        st.page_link(page, label=label, icon=icon)
