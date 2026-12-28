"""Reusable UI building blocks (HTML is always escaped before rendering)."""

from __future__ import annotations

import datetime as dt
import functools
import logging
from dataclasses import dataclass
from typing import Callable, Iterable

import streamlit as st

from config.settings import get_settings
from utils.formatters import esc, fmt_date, fmt_date_or_datetime
from utils.helpers import initials

logger = logging.getLogger(__name__)


def html(markup: str) -> None:
    st.markdown(markup, unsafe_allow_html=True)


def icon(name: str) -> str:
    return f'<span class="msr">{esc(name)}</span>'


def page_header(title: str, subtitle: str, icon_name: str, as_of: dt.date | dt.datetime | None = None,
                extra_chips: Iterable[str] = ()) -> None:
    chips = list(extra_chips)
    if as_of:
        chips.append(f'<span class="hr-chip">{icon("calendar_today")} As of {esc(fmt_date_or_datetime(as_of))}</span>')
    label = "HR API test data" if get_settings().data_source == "api" else "Demonstration data"
    chips.append(f'<span class="hr-chip demo">{icon("science")} {label}</span>')
    html(
        f'<div class="hr-header"><div class="hr-header-left">'
        f'<div class="hr-header-icon">{icon(icon_name)}</div>'
        f'<div><h1>{esc(title)}</h1><p>{esc(subtitle)}</p></div></div>'
        f'<div class="hr-header-right">{"".join(chips)}</div></div>'
    )


def chip(text: str, kind: str = "", icon_name: str | None = None) -> str:
    ic = icon(icon_name) if icon_name else ""
    return f'<span class="hr-chip {esc(kind)}">{ic}{esc(text)}</span>'


@dataclass
class KPI:
    label: str
    value: str
    sub: str = ""          # may contain trusted HTML from `delta_html`
    icon: str = "insights"
    tone: str = "blue"     # blue | green | red | amber | violet | teal


def delta_html(current: float, previous: float | None, suffix: str = "", higher_is_better: bool = True,
               label: str = "vs previous day") -> str:
    if previous is None:
        return ""
    diff = current - previous
    if abs(diff) < 1e-9:
        return f"No change {esc(label)}"
    good = (diff > 0) == higher_is_better
    arrow = "▲" if diff > 0 else "▼"
    value = f"{abs(diff):.1f}" if isinstance(diff, float) and not float(diff).is_integer() else f"{abs(int(diff))}"
    return f'<span class="{"up" if good else "down"}">{arrow} {value}{esc(suffix)}</span> {esc(label)}'


def kpi_cards(kpis: list[KPI]) -> None:
    cards = "".join(
        f'<div class="hr-kpi tone-{esc(k.tone)}"><div class="hr-kpi-top">'
        f'<span class="hr-kpi-label">{esc(k.label)}</span>'
        f'<span class="hr-kpi-icon">{icon(k.icon)}</span></div>'
        f'<div class="hr-kpi-value">{esc(k.value)}</div>'
        f'<div class="hr-kpi-sub">{k.sub}</div></div>'
        for k in kpis
    )
    html(f'<div class="hr-kpi-grid">{cards}</div>')


def card(key: str):
    """A styled card container. Use as `with card("name"):`."""
    return st.container(key=f"card_{key}")


def card_title(title: str, subtitle: str = "", right: str = "") -> None:
    html(
        f'<div class="hr-card-title"><h3>{esc(title)}</h3>{right}</div>'
        + (f'<p class="hr-card-sub">{esc(subtitle)}</p>' if subtitle else "")
    )


STATUS_TONE = {
    "Present": "good", "Late": "warn", "Absent": "bad", "On Leave": "info",
    "Approved": "good", "Pending": "warn", "Rejected": "bad",
    "Active": "good", "Probation": "warn", "Contract": "info", "Resigned": "neutral",
    # workflow automation
    "Success": "good", "Failed": "bad", "Running": "info", "Queued": "warn", "Skipped": "neutral",
    "Inactive": "neutral", "Not imported": "warn", "Unknown": "neutral", "Connected": "good", "Offline": "bad",
    "Disabled": "neutral",
}


def badge(text: str) -> str:
    return f'<span class="hr-badge {STATUS_TONE.get(text, "neutral")}">{esc(text)}</span>'


def banner(text: str, kind: str = "info", icon_name: str = "info") -> None:
    html(f'<div class="hr-banner {esc(kind)}">{icon(icon_name)}<div>{text}</div></div>')


def demo_notice(text: str) -> None:
    banner(esc(text), "warn", "science")


def empty_state(message: str, icon_name: str = "inbox") -> None:
    html(f'<div class="hr-empty">{icon(icon_name)}{esc(message)}</div>')


def person_rows(rows: list[tuple[str, str, str]]) -> None:
    """rows: (name, subtitle, right-side HTML badge)."""
    if not rows:
        return
    items = "".join(
        f'<div class="hr-row"><div class="hr-avatar">{esc(initials(name))}</div>'
        f'<div class="hr-row-main"><div class="hr-row-title">{esc(name)}</div>'
        f'<div class="hr-row-sub">{esc(sub)}</div></div>{right}</div>'
        for name, sub, right in rows
    )
    html(items)


def status_styler(df, columns: Iterable[str] = ("Status",)):
    """Pandas Styler that tints status cells (works in light and dark themes)."""
    colors = {
        "Present": "rgba(10,172,35,0.16)", "Late": "rgba(251,179,21,0.22)", "Absent": "rgba(220,60,61,0.18)",
        "On Leave": "rgba(37,125,224,0.16)", "Approved": "rgba(10,172,35,0.16)",
        "Pending": "rgba(251,179,21,0.22)", "Rejected": "rgba(220,60,61,0.18)",
        "Active": "rgba(10,172,35,0.16)", "Probation": "rgba(251,179,21,0.22)",
        "Contract": "rgba(37,125,224,0.16)", "Resigned": "rgba(128,128,128,0.18)",
        "Not Checked In": "rgba(128,128,128,0.18)",
        "Success": "rgba(10,172,35,0.16)", "Failed": "rgba(220,60,61,0.18)", "Running": "rgba(37,125,224,0.16)",
        "Queued": "rgba(251,179,21,0.22)", "Skipped": "rgba(128,128,128,0.18)",
    }
    cols = [c for c in columns if c in df.columns]
    return df.style.map(lambda v: f"background-color: {colors[v]}" if v in colors else "", subset=cols)


def guarded(render: Callable[[], None]) -> Callable[[], None]:
    """Error boundary: shows a friendly message instead of a Python traceback."""

    @functools.wraps(render)
    def wrapper() -> None:
        try:
            render()
        except Exception as exc:  # noqa: BLE001
            if exc.__class__.__name__ in ("RerunException", "StopException", "RerunData"):
                raise
            if exc.__class__.__name__ == "SessionExpiredError":  # back to the login page
                from frontend.state import end_session

                end_session(str(exc))
                st.rerun()
            logger.exception("Unhandled error while rendering %s", render.__name__)
            st.error(
                "Something went wrong while displaying this page. The error has been logged. "
                "Try refreshing the page; if the problem continues, reload the data from the Settings page.",
                icon=":material/error:",
            )
            with st.expander("Technical details"):
                st.caption(f"{exc.__class__.__name__}: {exc}")

    return wrapper
