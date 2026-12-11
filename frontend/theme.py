"""Theme detection and CSS injection."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import streamlit as st
import streamlit.components.v2 as components_v2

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


THEME_STATE_KEY = "_hr_theme"

# Invisible watcher. Streamlit sets `color-scheme` on .stApp as soon as the theme changes (menu -> Light /
# Dark / System), but it does not rerun the script. This component reports the active scheme to Python
# (which reruns the page so Plotly charts are redrawn in the right colours) and copies it onto <html>,
# so pop-ups and dialogs that render outside .stApp follow the theme too.
_WATCHER_JS = """
export default function(component) {
    const { setStateValue, data } = component;
    window.__hrThemeKnown = data && data.theme;
    const app = document.querySelector('.stApp');
    if (!app) return;
    const sync = () => {
        const scheme = getComputedStyle(app).colorScheme.includes('dark') ? 'dark' : 'light';
        const root = document.documentElement;
        root.style.colorScheme = scheme;
        root.dataset.hrTheme = scheme;
        if (scheme !== window.__hrThemeKnown && scheme !== window.__hrThemeSent) {
            window.__hrThemeSent = scheme;
            setStateValue('theme', scheme);
        }
    };
    if (window.__hrThemeObserver) window.__hrThemeObserver.disconnect();
    const observer = new MutationObserver(sync);
    observer.observe(app, { attributes: true, attributeFilter: ['class', 'style'] });
    window.__hrThemeObserver = observer;
    sync();
    return () => observer.disconnect();
}
"""

_watcher = None


def _context_theme() -> str | None:
    try:
        theme_type = st.context.theme.type
    except Exception:  # noqa: BLE001 - older Streamlit or unavailable during first run
        return None
    return theme_type if theme_type in ("light", "dark") else None


def current_theme() -> str:
    """'light' or 'dark', following Streamlit's active theme (main menu / OS preference)."""
    reported = st.session_state.get(THEME_STATE_KEY)
    return reported or _context_theme() or "light"


def watch_theme() -> None:
    """Mount the theme watcher (call once per run, before any chart is drawn)."""
    global _watcher
    try:
        if _watcher is None:
            _watcher = components_v2.component("hr_theme_watcher", js=_WATCHER_JS)
        with st.sidebar.container(key="hr_theme_watch"):
            result = _watcher(key="hr_theme_watcher", data={"theme": current_theme()},
                              on_theme_change=lambda: None)
        reported = getattr(result, "theme", None)
        if reported in ("light", "dark"):
            st.session_state[THEME_STATE_KEY] = reported
    except Exception:  # noqa: BLE001 - cosmetic; CSS still follows the theme without it
        pass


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
        "Not Checked In": "#9aa3af",  # neutral: not a state of concern yet (labelled, never colour-only)
    }
    return pal


@lru_cache(maxsize=1)
def _base_css(path: Path = CSS_PATH) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _token_css() -> str:
    """CSS variables that switch instantly with the active theme.

    Every colour is written as ``light-dark(<light>, <dark>)``. The browser resolves it against the
    ``color-scheme`` Streamlit puts on .stApp, so the custom styling follows the theme switcher at once,
    without waiting for a script rerun.
    """
    light, dark = TOKENS["light"], TOKENS["dark"]
    lines = [f"  --hr-{name}: light-dark({light[name]}, {dark[name]});" for name in light if name != "shadow"]
    lines.append(
        "  --hr-shadow: 0 1px 2px light-dark(rgba(16,24,40,0.04), rgba(0,0,0,0.3)),"
        " 0 2px 8px light-dark(rgba(16,24,40,0.04), rgba(0,0,0,0));"
    )
    return ":root {\n" + "\n".join(lines) + "\n}"


def inject_css() -> None:
    st.markdown(f"<style>{_token_css()}\n{_base_css()}</style>", unsafe_allow_html=True)
