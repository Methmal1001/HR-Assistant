"""Theme detection and CSS injection."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import streamlit as st

from config.constants import SERIES_DARK, SERIES_LIGHT, STATUS_COLORS
from config.settings import BASE_DIR

CSS_PATH = BASE_DIR / "assets" / "css" / "style.css"

TOKENS = {
    "light": {
        "page": "#f5f7fb", "sidebar": "#ffffff", "card": "#ffffff", "border": "#e5e9f0",
        "text": "#111827", "text-2": "#374151", "muted": "#6b7280",
        "accent": "#2563eb", "accent-2": "#4f46e5", "accent-soft": "#eaf1fe", "accent-shadow": "rgba(37,99,235,0.25)",
        "good-soft": "#e7f6ec", "good-text": "#047a1d",
        "warn-soft": "#fff4dc", "warn-text": "#9a5b00",
        "bad-soft": "#fdecec", "bad-text": "#b42318",
        "violet-soft": "#efebfd", "violet-text": "#5b3fd1",
        "teal-soft": "#e3f6f2", "teal-text": "#0b7a65",
        "neutral-soft": "#eef1f5",
        "shadow": "0 1px 2px rgba(16,24,40,0.04), 0 2px 8px rgba(16,24,40,0.04)",
    },
    "dark": {
        "page": "#0d1117", "sidebar": "#111722", "card": "#161c27", "border": "#263042",
        "text": "#eef1f6", "text-2": "#c9d1dc", "muted": "#94a0b2",
        "accent": "#5b9cf5", "accent-2": "#7c6cf0", "accent-soft": "rgba(91,156,245,0.14)",
        "accent-shadow": "rgba(0,0,0,0.35)",
        "good-soft": "rgba(10,172,35,0.16)", "good-text": "#53c556",
        "warn-soft": "rgba(251,179,21,0.15)", "warn-text": "#f6c453",
        "bad-soft": "rgba(220,60,61,0.18)", "bad-text": "#f07a7b",
        "violet-soft": "rgba(152,135,239,0.16)", "violet-text": "#b3a7f5",
        "teal-soft": "rgba(0,168,136,0.16)", "teal-text": "#3fd0b0",
        "neutral-soft": "rgba(255,255,255,0.07)",
        "shadow": "0 1px 2px rgba(0,0,0,0.3)",
    },
}

# Chart chrome per theme (from the validated reference palette)
CHART = {
    "light": {"surface": "#ffffff", "text": "#191919", "text2": "#666666", "grid": "#e7e7e7",
              "axis": "#c2c2c2", "series": SERIES_LIGHT},
    "dark": {"surface": "#161c27", "text": "#efefef", "text2": "#9c9c9c", "grid": "#2a3242",
             "axis": "#474747", "series": SERIES_DARK},
}


def current_theme() -> str:
    """'light' or 'dark', following Streamlit's active theme (Settings menu / OS preference)."""
    try:
        theme_type = st.context.theme.type
    except Exception:  # noqa: BLE001 - older Streamlit or unavailable during first run
        theme_type = None
    return theme_type if theme_type in ("light", "dark") else "light"


def chart_palette(theme: str | None = None) -> dict:
    theme = theme or current_theme()
    pal = dict(CHART[theme])
    s = pal["series"]
    pal["status"] = {
        "Present": STATUS_COLORS["good"],
        "Late": STATUS_COLORS["warning"],
        "Absent": STATUS_COLORS["critical"],
        "On Leave": s[0],
        "Approved": STATUS_COLORS["good"],
        "Pending": STATUS_COLORS["warning"],
        "Rejected": STATUS_COLORS["critical"],
    }
    return pal


@lru_cache(maxsize=1)
def _base_css(path: Path = CSS_PATH) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def inject_css() -> None:
    theme = current_theme()
    tokens = "\n".join(f"  --hr-{k}: {v};" for k, v in TOKENS[theme].items())
    st.markdown(f"<style>:root {{\n{tokens}\n}}\n{_base_css()}</style>", unsafe_allow_html=True)
