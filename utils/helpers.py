"""Generic helper functions (dates, text)."""

from __future__ import annotations

import calendar
import datetime as dt
import logging
import re

MONTH_NAMES = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTH_ABBR = {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def month_bounds(year: int, month: int) -> tuple[dt.date, dt.date]:
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, 1), dt.date(year, month, last)


def previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def working_days(start: dt.date, end: dt.date) -> list[dt.date]:
    days, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += dt.timedelta(days=1)
    return days


def time_to_minutes(value: dt.time | None) -> int | None:
    return None if value is None else value.hour * 60 + value.minute


def parse_month(text: str, reference: dt.date) -> tuple[int, int] | None:
    """Find a month reference in free text ("this month", "last month", "November 2026")."""
    q = text.lower()
    if re.search(r"\b(this|current) month\b", q) or "month-to-date" in q or "month to date" in q:
        return reference.year, reference.month
    if re.search(r"\b(last|previous|past) month\b", q):
        return previous_month(reference.year, reference.month)
    pattern = r"\b(" + "|".join(list(MONTH_NAMES) + [a for a in MONTH_ABBR if a != "may"]) + r")\b(?:\s+(\d{4}))?"
    match = re.search(pattern, q)
    if match:
        word = match.group(1)
        month = MONTH_NAMES.get(word) or MONTH_ABBR.get(word)
        if match.group(2):
            return int(match.group(2)), month
        year = reference.year if month <= reference.month else reference.year - 1
        return year, month
    return None


def parse_date(text: str, reference: dt.date) -> dt.date | None:
    """Find a single-day reference in free text ("today", "yesterday", "2026-12-08", "8 December")."""
    q = text.lower()
    iso = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", q)
    if iso:
        try:
            return dt.date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    months = "|".join(MONTH_NAMES)
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({months})(?:\s+(\d{{4}}))?\b", q) or None
    if m:
        day, month, year = int(m.group(1)), MONTH_NAMES[m.group(2)], m.group(3)
    else:
        m = re.search(rf"\b({months})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", q)
        if m:
            day, month, year = int(m.group(2)), MONTH_NAMES[m.group(1)], m.group(3)
    if m:
        try:
            return dt.date(int(year) if year else reference.year, month, day)
        except ValueError:
            return None
    if "yesterday" in q:
        day = reference - dt.timedelta(days=1)
        while day.weekday() >= 5:
            day -= dt.timedelta(days=1)
        return day
    if "today" in q or "right now" in q:
        return reference
    return None


def initials(name: str) -> str:
    parts = [p for p in name.split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
