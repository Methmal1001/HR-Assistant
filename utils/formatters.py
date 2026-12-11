"""Display formatting helpers."""

from __future__ import annotations

import datetime as dt
import html


def fmt_date(value: dt.date | None, long: bool = False) -> str:
    if value is None:
        return "-"
    if isinstance(value, dt.datetime):
        value = value.date()
    return value.strftime("%A, %d %B %Y" if long else "%d %b %Y")


def fmt_datetime(value: dt.datetime | None) -> str:
    """Date and time in the app's display format, e.g. "11 Dec 2026, 09:45 AM"."""
    if value is None:
        return "-"
    return value.strftime("%d %b %Y, %I:%M %p")


def fmt_date_or_datetime(value: dt.date | dt.datetime | None) -> str:
    """Datetimes get a time ("11 Dec 2026, 09:45 AM"); plain dates do not ("10 Dec 2026")."""
    return fmt_datetime(value) if isinstance(value, dt.datetime) else fmt_date(value)


def fmt_month(year: int, month: int) -> str:
    return dt.date(year, month, 1).strftime("%B %Y")


def fmt_pct(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}%"


def fmt_int(value: float | int | None) -> str:
    return "-" if value is None else f"{int(round(value)):,}"


def fmt_time(value: dt.time | None) -> str:
    """Clock time in 12-hour format, e.g. "08:42 AM"."""
    return "-" if value is None else value.strftime("%I:%M %p")


def fmt_days(value: float) -> str:
    return f"{value:g} day" + ("" if value == 1 else "s")


def tenure(joined: dt.date, reference: dt.date) -> str:
    months = (reference.year - joined.year) * 12 + reference.month - joined.month
    if reference.day < joined.day:
        months -= 1
    months = max(months, 0)
    years, rem = divmod(months, 12)
    if years and rem:
        return f"{years} yr {rem} mo"
    if years:
        return f"{years} yr"
    return f"{rem} mo" if rem else "< 1 mo"


def esc(value: object) -> str:
    """Escape any value for safe inclusion in HTML."""
    return html.escape(str(value), quote=True)
